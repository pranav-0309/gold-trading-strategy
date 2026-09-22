/**
 * Market store — the single bridge between the real REST/WebSocket layer and the UI.
 *
 * Subscriber-counted lifecycle (StrictMode double-mount safe): each `start()`
 * adds a subscriber and each `stop()` removes one. Only the 0→1 transition
 * wires the stream subscription, connects the socket and kicks off REST
 * hydration; only the 1→0 transition unsubscribes and disconnects. A
 * mount-unmount-mount sequence therefore ends connected with exactly one
 * hydration in flight — overlapping hydrations carry a generation id and
 * stale generations are discarded, and a socket-event epoch keeps in-flight
 * snapshots from clobbering fresher live state. All live updates flow
 * through the registered stream handler; initial state (candles per
 * timeframe, positions, account, recent agent runs) is fetched from
 * realTradingApi during `init()`.
 *
 * Notes:
 * - Server positions (with currentPrice/pnl) are authoritative: snapshots and
 *   `position_update` events replace the list wholesale — no client-side P&L
 *   recompute exists here.
 * - `tick.symbol` is informational (backend emits "XAUUSD-VIP") — never gated.
 * - On socket reconnect (`rehydratedEpoch` bump from the connection store),
 *   REST snapshots are re-fetched before trusting deltas again, because deltas
 *   missed during an outage are never backfilled.
 * - `system_state` arrives over the socket and updates this store's own
 *   `systemState` field (the app store wires its side separately).
 */
import { useEffect } from 'react';
import { create } from 'zustand';
import type {
  AccountSummary,
  AgentRun,
  Candle,
  Position,
  StreamEvent,
  SystemState,
  Tick,
  Timeframe,
} from '../api/contract';
import { TIMEFRAMES } from '../api/contract';
import { getToken } from '@/api/real/auth';
import { realTradingApi } from '@/api/real/rest';
import { connect, disconnect, subscribe } from '@/api/real/socket';
import { useConnectionStore } from './connection';

export interface MarketState {
  // -- live data -------------------------------------------------------------
  tick: Tick | null;
  /** Current bid price. */
  price: number;
  /** Ask - bid in USD. */
  spread: number;
  /** Historical candles per timeframe (most recent last). */
  candles: Record<Timeframe, Candle[]>;
  /** The forming M5 candle (live aggregation from the stream). */
  formingCandle: Candle | null;
  positions: Position[];
  account: AccountSummary | null;
  /** Rolling agent-run feed, newest first, capped at 50. */
  agentRuns: AgentRun[];
  systemState: SystemState;
  /** Set when the initial REST hydration fails (backend down); cleared on success. */
  initError: string | null;
  /** Set when a timeframe-tab refreshCandles fetch fails; cleared on success or timeframe change. */
  candlesError: string | null;
  /** Pan-left paging: true while an older page is in flight per timeframe. */
  olderLoading: Record<Timeframe, boolean>;
  /** Pan-left paging: true once the server returned a short/empty page per timeframe. */
  historyExhausted: Record<Timeframe, boolean>;

  // -- actions ---------------------------------------------------------------
  init: () => Promise<void>;
  start: () => void;
  stop: () => void;
  refreshCandles: (timeframe: Timeframe) => Promise<void>;
  /** Fetch the page before the oldest loaded bar and prepend it (chart pan-left). */
  loadOlder: (timeframe: Timeframe) => Promise<void>;
}

const MAX_AGENT_RUNS = 50;

/**
 * The dashboard renders a single instrument (XAU/USD) from a stream that also
 * carries other symbols (the broker polls USDX. alongside gold). Only the gold
 * ticks may drive the hero/chart — a USDX. tick would otherwise overwrite the
 * price with ~100 and invert the bid/ask display. The wire symbol is broker-
 * specific ("XAUUSD-VIP"), so match the instrument root rather than a literal.
 */
const GOLD_SYMBOL_PREFIX = 'XAUUSD';

function isGoldTick(symbol: string): boolean {
  return symbol.startsWith(GOLD_SYMBOL_PREFIX);
}

/** Chart window per timeframe (backend `/api/history` max). The server
 * defaults to 500 when omitted — 500 M5 bars is under two days, which is
 * why the chart must ask explicitly. */
const HISTORY_LIMIT = 2000;

/** In-memory cap per timeframe for pan-left paging: prepend trims the left
 * edge from the right, so the live right-edge appends coexist untouched. */
const MAX_CHART_BARS: Record<Timeframe, number> = { M5: 50000, M15: 30000, H1: 15000, H4: 10000 };

/** Overlay any live-appended M5 bars (newer than the fetch) onto the history. */
function mergeM5(history: Candle[], live: Candle[]): Candle[] {
  if (live.length === 0) return history;
  const last = history[history.length - 1];
  const extra = last ? live.filter((c) => c.time > last.time) : live;
  return extra.length > 0 ? [...history, ...extra].slice(-MAX_CHART_BARS['M5']) : history;
}

/** Preserve pan-left depth on snapshot refresh: if live state holds more bars
 * than the fresh newest page, keep the live bars older than the fresh window
 * and prepend them (fresh window already oldest-first). */
function preserveDepth(fetched: Candle[], live: Candle[], cap: number): Candle[] {
  if (live.length > fetched.length && fetched.length > 0) {
    const cutoff = fetched[0].time;
    const older = live.filter((b) => b.time < cutoff);
    if (older.length > 0) return [...older, ...fetched].slice(-cap);
  }
  return fetched;
}

/** Merge snapshot + live agent runs, newest-first by trigger time, capped. */
function mergeAgentRuns(snapshot: AgentRun[], live: AgentRun[]): AgentRun[] {
  const seen = new Set<string>();
  const merged: AgentRun[] = [];
  for (const run of [...live, ...snapshot]) {
    if (seen.has(run.id)) continue;
    seen.add(run.id);
    merged.push(run);
  }
  merged.sort((a, b) => b.triggeredAt - a.triggeredAt);
  return merged.slice(0, MAX_AGENT_RUNS);
}

export const useMarketStore = create<MarketState>((set, get) => {
  let unsubStream: (() => void) | null = null;
  let unsubRehydrate: (() => void) | null = null;
  /** M3: active useMarketStream subscribers; only 0→1 wires up, only 1→0 tears down. */
  let subscribers = 0;
  /** M14: bumps on every hydration fetch start; completions from older generations are dropped. */
  let hydrationSeq = 0;
  /** M14: bumps on every state-carrying socket event; hydration completions compare against it. */
  let socketSeq = 0;

  /** Re-fetch REST snapshots after a reconnect (deltas are never backfilled). */
  const refreshSnapshots = async (): Promise<void> => {
    const myHydration = ++hydrationSeq;
    const socketMark = socketSeq;
    let account: AccountSummary;
    let positions: Position[];
    let agentRuns: AgentRun[];
    let candleLists: Candle[][];
    try {
      [account, positions, agentRuns, ...candleLists] = await Promise.all([
        realTradingApi.getAccountSummary(),
        realTradingApi.getPositions(),
        realTradingApi.getAgentRuns(),
        ...TIMEFRAMES.map((tf) => realTradingApi.getHistory(tf, HISTORY_LIMIT)),
      ]);
    } catch {
      // The connection banner + data-age readout already surface the outage;
      // the next rehydrate (or a manual retry via init) recovers.
      return;
    }
    if (myHydration !== hydrationSeq) return; // Superseded by a newer hydration.
    const live = get();
    const candles = {} as Record<Timeframe, Candle[]>;
    TIMEFRAMES.forEach((tf, i) => {
      candles[tf] =
        tf === 'M5'
          ? mergeM5(candleLists[i], live.candles.M5)
          : preserveDepth(candleLists[i], live.candles[tf], MAX_CHART_BARS[tf]);
    });
    const clearedExhausted = { M5: false, M15: false, H1: false, H4: false } as Record<
      Timeframe,
      boolean
    >;
    if (socketMark === socketSeq) {
      set({
        account,
        positions,
        agentRuns: agentRuns.slice(0, MAX_AGENT_RUNS),
        candles,
        historyExhausted: clearedExhausted,
      });
      return;
    }
    // Socket events landed mid-fetch — their state is fresher than this
    // snapshot, so keep live values where present and fill gaps from it.
    set({
      account: live.account ?? account,
      positions: live.positions.length > 0 ? live.positions : positions,
      agentRuns: mergeAgentRuns(agentRuns, live.agentRuns),
      candles,
      historyExhausted: clearedExhausted,
    });
  };

  const handleEvent = (event: StreamEvent) => {
    // Bare ticks carry no snapshot-overlapping state (price/spread only, which
    // snapshots never set except init's first-price fallback, guarded by the
    // price check there) — counting them would make every refresh under a live
    // feed look raced and discard itself.
    if (event.type !== 'tick') socketSeq += 1;
    switch (event.type) {
      case 'tick': {
        const tick = event.tick;
        // Non-gold ticks (USDX.) are on the stream but must not move the hero.
        if (!isGoldTick(tick.symbol)) break;
        set({
          tick,
          price: tick.bid,
          spread: Math.round((tick.ask - tick.bid) * 100) / 100,
        });
        break;
      }
      case 'account_snapshot': {
        const patch: Partial<MarketState> = {
          account: event.account,
          formingCandle: event.formingCandle,
          // Live data arrived — any earlier hydration failure is resolved.
          initError: null,
        };
        if (event.lastCompletedCandle) {
          const m5 = get().candles.M5;
          const last = m5[m5.length - 1];
          if (!last || event.lastCompletedCandle.time > last.time) {
            patch.candles = {
              ...get().candles,
              M5: [...m5.slice(-(MAX_CHART_BARS['M5'] - 1)), event.lastCompletedCandle],
            };
          }
        }
        set(patch);
        break;
      }
      case 'agent_event': {
        set({ agentRuns: [event.run, ...get().agentRuns].slice(0, MAX_AGENT_RUNS) });
        break;
      }
      case 'position_update': {
        set({ positions: event.positions.map((p) => ({ ...p })) });
        break;
      }
      case 'system_state': {
        set({ systemState: event.state });
        break;
      }
    }
  };

  return {
    tick: null,
    price: 0,
    spread: 0,
    candles: { M5: [], M15: [], H1: [], H4: [] },
    formingCandle: null,
    positions: [],
    account: null,
    agentRuns: [],
    systemState: 'running',
    initError: null,
    candlesError: null,
    olderLoading: { M5: false, M15: false, H1: false, H4: false },
    historyExhausted: { M5: false, M15: false, H1: false, H4: false },

    init: async () => {
      const myHydration = ++hydrationSeq;
      const socketMark = socketSeq;
      set({ initError: null });
      let account: AccountSummary;
      let positions: Position[];
      let agentRuns: AgentRun[];
      let candleLists: Candle[][];
      try {
        [account, positions, agentRuns, ...candleLists] = await Promise.all([
          realTradingApi.getAccountSummary(),
          realTradingApi.getPositions(),
          realTradingApi.getAgentRuns(),
          ...TIMEFRAMES.map((tf) => realTradingApi.getHistory(tf, HISTORY_LIMIT)),
        ]);
      } catch {
        // Name the surface, never a status code; the view retries via init().
        set({ initError: 'Live data unavailable' });
        return;
      }
      if (myHydration !== hydrationSeq) return; // Superseded by a newer hydration.
      if (socketMark !== socketSeq || get().price !== 0) {
        // Socket state arrived during hydration (or a tick set the live
        // price): keep the live values and merge the hydrated data around
        // them instead of clobbering fresher state.
        const live = get();
        const candles = {} as Record<Timeframe, Candle[]>;
        TIMEFRAMES.forEach((tf, i) => {
          candles[tf] = tf === 'M5' ? mergeM5(candleLists[i], live.candles.M5) : candleLists[i];
        });
        set({
          account: live.account ?? account,
          positions: live.positions.length > 0 ? live.positions : positions,
          agentRuns: mergeAgentRuns(agentRuns, live.agentRuns),
          candles,
          historyExhausted: { M5: false, M15: false, H1: false, H4: false },
        });
        return;
      }
      const candles = {} as Record<Timeframe, Candle[]>;
      TIMEFRAMES.forEach((tf, i) => {
        candles[tf] = candleLists[i];
      });
      set({
        account,
        positions,
        agentRuns: agentRuns.slice(0, MAX_AGENT_RUNS),
        candles,
        historyExhausted: { M5: false, M15: false, H1: false, H4: false },
        // Pre-tick fallback is the latest M5 close; when history is empty the
        // price stays 0 (loading) so the hero shows its placeholder, never a
        // magic constant.
        price: candles.M5[candles.M5.length - 1]?.close ?? get().price,
      });
    },

    start: () => {
      subscribers += 1;
      if (subscribers > 1) return; // Already wired; this subscriber shares the stream.
      // 0→1 transition: wire the stream + kick off initial REST hydration.
      unsubStream = subscribe(handleEvent);
      unsubRehydrate = useConnectionStore.subscribe((s, prev) => {
        if (s.rehydratedEpoch !== prev.rehydratedEpoch) void refreshSnapshots();
      });
      const token = getToken();
      if (token) connect(import.meta.env.VITE_WS_URL, token);
      void get().init();
    },

    stop: () => {
      if (subscribers <= 0) return;
      subscribers -= 1;
      if (subscribers > 0) return; // Remaining subscribers keep the stream alive.
      // 1→0 transition: tear down everything start() set up.
      unsubStream?.();
      unsubStream = null;
      unsubRehydrate?.();
      unsubRehydrate = null;
      disconnect();
    },

    refreshCandles: async (timeframe: Timeframe) => {
      if (!TIMEFRAMES.includes(timeframe)) {
        // Invalid input (e.g. 'M1', which the server rejects with 422) must
        // surface — silently keeping stale bars would lie about freshness.
        console.warn(`[market] refreshCandles: unknown timeframe "${timeframe}"`);
        throw new Error(`Unknown timeframe: ${timeframe}`);
      }
      try {
        const candles = await realTradingApi.getHistory(timeframe, HISTORY_LIMIT);
        set({
          candles: { ...get().candles, [timeframe]: candles },
          candlesError: null,
          historyExhausted: { ...get().historyExhausted, [timeframe]: false },
          olderLoading: { ...get().olderLoading, [timeframe]: false },
        });
      } catch {
        // Request failures keep last-known bars; staleness is visible via the
        // top-bar data-age readout and the connection banner, and recorded in
        // candlesError so the chart panel can show a per-chart retry affordance.
        set({ candlesError: 'Candle history unavailable' });
      }
    },

    loadOlder: async (timeframe: Timeframe) => {
      const state = get();
      const current = state.candles[timeframe];
      if (state.olderLoading[timeframe] || state.historyExhausted[timeframe]) return;
      if (current.length === 0) return;
      // Anchor + hydration mark: a reset (init/refreshSnapshots/refreshCandles)
      // replacing the series while the page is in flight must not prepend the
      // stale page onto the new series. hydrationSeq covers init/refresh
      // paths (they bump it); the anchor check covers refreshCandles (which
      // replaces the series without bumping hydrationSeq).
      const anchor = current[0].time;
      const hydrationMark = hydrationSeq;
      set({ olderLoading: { ...get().olderLoading, [timeframe]: true } });
      let page: Candle[];
      try {
        page = await realTradingApi.getHistory(timeframe, HISTORY_LIMIT, anchor);
      } catch {
        // Failure clears the loading flag WITHOUT marking exhausted so a
        // retry can refetch; candlesError surfaces the chart retry affordance.
        set({
          olderLoading: { ...get().olderLoading, [timeframe]: false },
          candlesError: 'Candle history unavailable',
        });
        return;
      }
      if (hydrationMark !== hydrationSeq) {
        set({ olderLoading: { ...get().olderLoading, [timeframe]: false } });
        return;
      }
      const latest = get().candles[timeframe];
      if (latest.length === 0 || latest[0].time !== anchor) {
        set({ olderLoading: { ...get().olderLoading, [timeframe]: false } });
        return;
      }
      // Dedupe: drop any bar at/after the anchor (overlap with the live edge);
      // the page already arrives oldest-first, so prepend keeps order.
      const older = page.filter((b) => b.time < anchor);
      const merged = [...older, ...latest].slice(-MAX_CHART_BARS[timeframe]);
      // Only an empty page means the server has no more bars — a short page
      // alone must NOT latch exhausted (history may still exist server-side).
      const exhausted = page.length === 0;
      set({
        candles: { ...get().candles, [timeframe]: merged },
        olderLoading: { ...get().olderLoading, [timeframe]: false },
        historyExhausted: exhausted
          ? { ...get().historyExhausted, [timeframe]: true }
          : get().historyExhausted,
        candlesError: null,
      });
    },
  };
});

/**
 * React hook — subscribes the component to the live stream for its lifetime.
 * Reference-counted: N concurrent mounters share one connection, and the
 * stream stays up until the last one unmounts. Safe under React StrictMode
 * double-mount (mount-unmount-mount ends connected with one hydration).
 */
export function useMarketStream(): void {
  const start = useMarketStore((s) => s.start);
  const stop = useMarketStore((s) => s.stop);
  useEffect(() => {
    start();
    return () => stop();
  }, [start, stop]);
}
