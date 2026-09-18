/**
 * Real REST transport — authenticated fetch wrapper (Phase 6).
 *
 * - Base URL comes from `VITE_API_BASE_URL` (see `frontend/.env`).
 * - Every request attaches `Authorization: Bearer <token>` when a token is
 *   available (see `api/real/auth.ts`, which wires the provider below).
 * - Failures are thrown as `ApiError`, which always carries the HTTP `status`.
 *   Branch on `status`, NOT on the envelope `code`: e.g. a 409 means "busy"
 *   even though the envelope code is the generic `"conflict"`.
 * - A 401 on an authenticated request clears the session via the
 *   `onUnauthorized` subscribers (auth storage clears itself; the app store
 *   subscribes its logout). This module never imports stores — no cycles.
 */

export const API_BASE_URL: string = (import.meta.env.VITE_API_BASE_URL ?? '').replace(
  /\/+$/,
  '',
);

/** Typed REST failure. `status` is the HTTP status (0 = network failure). */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail?: unknown;

  constructor(message: string, opts: { status: number; code: string; detail?: unknown }) {
    super(message);
    this.name = 'ApiError';
    this.status = opts.status;
    this.code = opts.code;
    this.detail = opts.detail;
  }
}

export function isApiError(err: unknown): err is ApiError {
  return err instanceof ApiError;
}

// ---------------------------------------------------------------------------
// Token provider (wired by api/real/auth.ts — keeps this module store-free)
// ---------------------------------------------------------------------------

type TokenProvider = () => string | null;

let tokenProvider: TokenProvider = () => null;

/** Register the source of the bearer token (auth.ts registers `getToken`). */
export function setTokenProvider(fn: TokenProvider): void {
  tokenProvider = fn;
}

// ---------------------------------------------------------------------------
// 401 signal (token-clear + logout; wired by auth.ts and the app store)
// ---------------------------------------------------------------------------

export type UnauthorizedCallback = () => void;

const unauthorizedListeners = new Set<UnauthorizedCallback>();

/**
 * Subscribe to 401s on authenticated requests. Returns an unsubscribe fn.
 * auth.ts subscribes storage-clearing; the app store subscribes logout.
 */
export function onUnauthorized(cb: UnauthorizedCallback): () => void {
  unauthorizedListeners.add(cb);
  return () => {
    unauthorizedListeners.delete(cb);
  };
}

function notifyUnauthorized(): void {
  for (const cb of [...unauthorizedListeners]) {
    try {
      cb();
    } catch {
      // One bad listener must not break the rest.
    }
  }
}

// ---------------------------------------------------------------------------
// Request
// ---------------------------------------------------------------------------

export interface ApiRequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE';
  query?: Record<string, string | number | boolean | undefined | null>;
  body?: unknown;
  signal?: AbortSignal;
  /** Attach the Authorization header (default true). Login passes false. */
  auth?: boolean;
}

function buildUrl(path: string, query?: ApiRequestOptions['query']): string {
  let qs = '';
  if (query) {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== null) params.set(key, String(value));
    }
    const flat = params.toString();
    if (flat) qs = `?${flat}`;
  }
  return `${API_BASE_URL}${path}${qs}`;
}

function safeParse(text: string): unknown {
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return undefined;
  }
}

function errorEnvelope(
  data: unknown,
  status: number,
): { code: string; message: string; detail?: unknown } {
  if (data !== null && typeof data === 'object' && 'error' in data) {
    const nested = (data as { error: unknown }).error;
    if (nested !== null && typeof nested === 'object') {
      const { code, message, detail } = nested as {
        code?: unknown;
        message?: unknown;
        detail?: unknown;
      };
      return {
        code: typeof code === 'string' ? code : 'error',
        message: typeof message === 'string' ? message : `Request failed (${status})`,
        detail,
      };
    }
  }
  return { code: 'error', message: `Request failed (${status})` };
}

/**
 * Authenticated JSON request. Server DTOs are returned as-is (no reshaping).
 * Resolve type is `T`; empty bodies (kill/resume) resolve `undefined`.
 */
export async function apiRequest<T>(path: string, opts: ApiRequestOptions = {}): Promise<T> {
  const { method = 'GET', query, body, signal, auth = true } = opts;
  const headers: Record<string, string> = {};
  if (auth) {
    const token = tokenProvider();
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
  }
  let fetchBody: string | undefined;
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    fetchBody = JSON.stringify(body);
  }
  let res: Response;
  try {
    res = await fetch(buildUrl(path, query), { method, headers, body: fetchBody, signal });
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err;
    throw new ApiError('Network request failed', { status: 0, code: 'network_error' });
  }
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  const data: unknown = text ? safeParse(text) : undefined;
  if (!res.ok) {
    const { code, message, detail } = errorEnvelope(data, res.status);
    // 401 on an auth-required request fires the logout signal even when no
    // token was sent (an expired token yields no header, yet the 401 still
    // means the session is dead). Login itself passes auth:false, so its 401
    // means bad credentials — never an expired session.
    if (res.status === 401 && auth) notifyUnauthorized();
    throw new ApiError(message, { status: res.status, code, detail });
  }
  return data as T;
}
