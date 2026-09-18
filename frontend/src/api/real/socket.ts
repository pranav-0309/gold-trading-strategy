/**
 * Real WebSocket stream client — Phase 6 live-data transport.
 *
 * Native `WebSocket` only (no new dependencies). The wire format is the
 * backend envelope `{"type": envelope.type, **envelope.payload}`
 * (see `backend/app/api/ws.py`); {@link fromWireEvent} maps it onto the
 * contract `StreamEvent` union in the ONE sanctioned place.
 *
 * Rules honored here:
 * - Unknown event types (e.g. `loop_recovered`, emitted on boot/recovery)
 *   are dropped, never crash.
 * - `tick.symbol` is informational — never gated (the backend emits
 *   `"XAUUSD-VIP"`, not the contract literal).
 * - A `4401` close means the token is missing/invalid: never retry with the
 *   same token; notify `onUnauthorized` listeners so the app can re-login
 *   (callback pattern, no store imports, no cycles — mirrors the REST client).
 * - Any other abnormal close reconnects with capped exponential backoff and
 *   drives status listeners (consumed by `store/connection.ts`).
 *
 * Event fan-out: many subscribers, each removable.
 */
import type { StreamEvent, StreamHandler, Tick } from '../contract';

/** Application-level "unauthorized" close code (4xxx = application range). */
export const WS_UNAUTHORIZED_CODE = 4401;

export type ConnectionStatus = 'connecting' | 'live' | 'reconnecting' | 'offline';

export interface StreamStatusDetail {
  status: ConnectionStatus;
  /** Consecutive failed attempts (0 while connecting/live). */
  attempt: number;
}

type StatusHandler = (detail: StreamStatusDetail) => void;
type UnauthorizedHandler = () => void;

const RECONNECT_BASE_MS = 1000;
const RECONNECT_MAX_MS = 30_000;
const RECONNECT_JITTER_MS = 250;

let socket: WebSocket | null = null;
let status: ConnectionStatus = 'offline';
let attempt = 0;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
let manualClose = false;
let lastUrl: string | null = null;
let lastToken: string | null = null;

const eventHandlers = new Set<StreamHandler>();
const statusHandlers = new Set<StatusHandler>();
const unauthorizedHandlers = new Set<UnauthorizedHandler>();

// -- URL --------------------------------------------------------------------

function normalizeBase(raw: string): string {
  const trimmed = raw.replace(/\/+$/, '');
  if (/^https:\/\//i.test(trimmed)) return `wss://${trimmed.slice('https://'.length)}`;
  if (/^http:\/\//i.test(trimmed)) return `ws://${trimmed.slice('http://'.length)}`;
  return trimmed;
}

/**
 * Resolve a base URL (e.g. `VITE_WS_URL`, which is `http://…`) to the full
 * stream URL. Already-correct `ws(s)://` URLs and a present `/ws/stream`
 * path pass through untouched.
 */
export function resolveStreamUrl(base: string): string {
  const ws = normalizeBase(base);
  return ws.endsWith('/ws/stream') ? ws : `${ws}/ws/stream`;
}

/** Append the `?token=` auth query (the browser WebSocket API takes no headers). */
export function buildStreamUrl(base: string, token: string): string {
  const url = resolveStreamUrl(base);
  const sep = url.includes('?') ? '&' : '?';
  return `${url}${sep}token=${encodeURIComponent(token)}`;
}

// -- envelope mapping (single sanctioned mapping point) ---------------------

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

/** Narrow an already shape-checked payload to its contract type. */
function asContract<T>(value: unknown): T {
  return value as T;
}

/**
 * Map one wire envelope onto the contract `StreamEvent` union.
 * Returns `null` for unknown types (`loop_recovered`, future additions) and
 * malformed payloads — callers drop those silently. Never throws.
 */
export function fromWireEvent(raw: unknown): StreamEvent | null {
  if (!isRecord(raw) || typeof raw.type !== 'string') return null;
  switch (raw.type) {
    case 'tick': {
      if (!isRecord(raw.tick)) return null;
      const { bid, ask, timestamp } = raw.tick;
      if (typeof bid !== 'number' || typeof ask !== 'number' || typeof timestamp !== 'number') {
        return null;
      }
      // Symbol is informational (backend sends "XAUUSD-VIP") — never gated.
      return { type: 'tick', tick: { ...raw.tick, bid, ask, timestamp } as Tick };
    }
    case 'position_update': {
      if (!Array.isArray(raw.positions)) return null;
      type Update = Extract<StreamEvent, { type: 'position_update' }>;
      return {
        type: 'position_update',
        positions: asContract<Update['positions']>(raw.positions),
        ...(isRecord(raw.closed) ? { closed: asContract<Update['closed']>(raw.closed) } : {}),
      };
    }
    case 'agent_event': {
      if (!isRecord(raw.run)) return null;
      return {
        type: 'agent_event',
        run: asContract<Extract<StreamEvent, { type: 'agent_event' }>['run']>(raw.run),
      };
    }
    case 'account_snapshot': {
      if (!isRecord(raw.account)) return null;
      type Snapshot = Extract<StreamEvent, { type: 'account_snapshot' }>;
      return {
        type: 'account_snapshot',
        account: asContract<Snapshot['account']>(raw.account),
        formingCandle:
          raw.formingCandle === null || raw.formingCandle === undefined
            ? null
            : asContract<Snapshot['formingCandle']>(raw.formingCandle),
        lastCompletedCandle:
          raw.lastCompletedCandle === null || raw.lastCompletedCandle === undefined
            ? null
            : asContract<Snapshot['lastCompletedCandle']>(raw.lastCompletedCandle),
      };
    }
    case 'system_state': {
      if (raw.state !== 'running' && raw.state !== 'paused') return null;
      return { type: 'system_state', state: raw.state };
    }
    default:
      return null;
  }
}

// -- subscriptions -----------------------------------------------------------

/** Fan-out for mapped contract events. */
export function subscribe(handler: StreamHandler): () => void {
  eventHandlers.add(handler);
  return () => {
    eventHandlers.delete(handler);
  };
}

export function onStatusChange(handler: StatusHandler): () => void {
  statusHandlers.add(handler);
  return () => {
    statusHandlers.delete(handler);
  };
}

/**
 * Logout signal for `4401` closes — same callback pattern as the REST client:
 * the app wires this to its logout/login flow. No store imports here.
 */
export function onUnauthorized(handler: UnauthorizedHandler): () => void {
  unauthorizedHandlers.add(handler);
  return () => {
    unauthorizedHandlers.delete(handler);
  };
}

export function getStatus(): ConnectionStatus {
  return status;
}

function emitStatus(next: ConnectionStatus, nextAttempt: number): void {
  status = next;
  attempt = nextAttempt;
  const detail: StreamStatusDetail = { status, attempt };
  for (const handler of [...statusHandlers]) handler(detail);
}

function notifyUnauthorized(): void {
  for (const handler of [...unauthorizedHandlers]) handler();
}

// -- connection lifecycle ----------------------------------------------------

function clearReconnectTimer(): void {
  if (reconnectTimer !== null) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
}

function teardownSocket(): void {
  if (socket !== null) {
    socket.onopen = null;
    socket.onmessage = null;
    socket.onclose = null;
    try {
      socket.close();
    } catch {
      // Already closed — nothing to do.
    }
    socket = null;
  }
}

function scheduleReconnect(failedAttempt: number): void {
  clearReconnectTimer();
  const backoff = Math.min(RECONNECT_BASE_MS * 2 ** (failedAttempt - 1), RECONNECT_MAX_MS);
  const delay = backoff + Math.floor(Math.random() * RECONNECT_JITTER_MS);
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    openSocket();
  }, delay);
}

function dispatchMessage(data: unknown): void {
  let raw: unknown;
  try {
    raw = JSON.parse(typeof data === 'string' ? data : String(data));
  } catch {
    return;
  }
  const event = fromWireEvent(raw);
  if (event === null) return;
  for (const handler of [...eventHandlers]) handler(event);
}

function openSocket(): void {
  if (lastUrl === null || lastToken === null) return;
  if (typeof WebSocket === 'undefined') {
    emitStatus('offline', attempt);
    return;
  }
  manualClose = false;
  clearReconnectTimer();
  teardownSocket();
  emitStatus('connecting', attempt);
  const ws = new WebSocket(buildStreamUrl(lastUrl, lastToken));
  socket = ws;
  ws.onopen = () => {
    if (socket !== ws) return;
    emitStatus('live', 0);
  };
  ws.onmessage = (msg: MessageEvent) => {
    if (socket !== ws) return;
    dispatchMessage(msg.data);
  };
  ws.onclose = (ev: CloseEvent) => {
    if (socket !== ws) return;
    socket = null;
    if (manualClose) {
      emitStatus('offline', 0);
      return;
    }
    if (ev.code === WS_UNAUTHORIZED_CODE) {
      // Stale/invalid token — never retry with it; signal re-login instead.
      emitStatus('offline', 0);
      notifyUnauthorized();
      return;
    }
    const failedAttempt = attempt + 1;
    emitStatus('reconnecting', failedAttempt);
    scheduleReconnect(failedAttempt);
  };
}

/**
 * Open (or re-open) the stream against `url` with `?token=` appended.
 * `url` may be the `VITE_WS_URL` base (`http://…` is normalized to `ws://`)
 * or the full `/ws/stream` URL.
 */
export function connect(url: string, token: string): void {
  lastUrl = url;
  lastToken = token;
  attempt = 0;
  openSocket();
}

/** Explicit teardown — goes `offline` with no retry. Keeps credentials for `retry`. */
export function disconnect(): void {
  manualClose = true;
  clearReconnectTimer();
  teardownSocket();
  emitStatus('offline', 0);
}

/**
 * Manual retry trigger: cancel any pending backoff and redial immediately
 * with the last URL/token. No-op before the first `connect()`.
 */
export function reconnectNow(): void {
  if (lastUrl === null || lastToken === null) return;
  attempt = 0;
  openSocket();
}
