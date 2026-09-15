/**
 * Market store — the single bridge between the mock stream/REST layer and the UI.
 *
 * Lazily initializes on first subscribe (StrictMode double-mount safe —
 * start/stop are reference-counted, stream start is idempotent). All live
 * updates flow through the registered stream handler; initial state (candles
 * per timeframe, positions, account, recent agent runs) is fetched from
 * mockApi during `init()`.
 *
 * Phase 6: swap the mock stream/API for the real WebSocket/REST client; the
 * store's public shape does not change.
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
import { computePositionPnl, computePositionPnlPct } from '../api/mock/generators';
import { mockApi, onSystemStateChange } from '../api/mock/rest';
import { mockStream } from '../api/mock/stream';

export { mockStream };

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

  // -- actions ---------------------------------------------------------------
  init: () => Promise<void>;
  start: () => void;
  stop: () => void;
  refreshCandles: (timeframe: Timeframe) => Promise<void>;
}

const MAX_AGENT_RUNS = 50;

/** Overlay any live-appended M5 bars (newer than the fetch) onto the history. */
function mergeM5(history: Candle[], live: Candle[]): Candle[] {
  if (live.length === 0) return history;
  const last = history[history.length - 1];
  const extra = last ? live.filter((c) => c.time > last.time) : live;
  return extra.length > 0 ? [...history, ...extra].slice(-600) : history;
}

export const useMarketStore = create<MarketState>((set, get) => {
  let unsubStream: (() => void) | null = null;
  let unsubSystemState: (() => void) | null = null;

  const handleEvent = (event: StreamEvent) => {
    switch (event.type) {
      case 'tick': {
        const tick = event.tick;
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
        };
        if (event.lastCompletedCandle) {
          const m5 = get().candles.M5;
          const last = m5[m5.length - 1];
          if (!last || event.lastCompletedCandle.time > last.time) {
            patch.candles = {
              ...get().candles,
              M5: [...m5.slice(-599), event.lastCompletedCandle],
            };
          }
        }
        const price = get().price;
        if (price > 0) {
          patch.positions = get().positions.map((p) => ({
            ...p,
            currentPrice: price,
            pnl: computePositionPnl(p.direction, p.entry, price, p.lots),
            pnlPct: computePositionPnlPct(p.direction, p.entry, price),
          }));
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

    init: async () => {
      const [account, positions, agentRuns, ...candleLists] = await Promise.all([
        mockApi.getAccountSummary(),
        mockApi.getPositions(),
        mockApi.getAgentRuns(),
        ...TIMEFRAMES.map((tf) => mockApi.getHistory(tf)),
      ]);
      if (get().price !== 0) {
        // A tick landed during hydration: keep the live price and merge in the
        // hydrated data instead of discarding it.
        const live = get().candles;
        const candles = {} as Record<Timeframe, Candle[]>;
        TIMEFRAMES.forEach((tf, i) => {
          candles[tf] = tf === 'M5' ? mergeM5(candleLists[i], live.M5) : candleLists[i];
        });
        set({
          account: get().account ?? account,
          positions: get().positions.length > 0 ? get().positions : positions,
          agentRuns:
            get().agentRuns.length > 0 ? get().agentRuns : agentRuns.slice(0, MAX_AGENT_RUNS),
          candles,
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
        price: candles.M5[candles.M5.length - 1]?.close ?? 2650,
      });
    },

    start: () => {
      const state = get();
      // First subscriber wires the stream + kicks off initial REST hydration.
      mockStream.start();
      unsubStream ??= mockStream.on(handleEvent);
      unsubSystemState ??= onSystemStateChange((s) => set({ systemState: s }));
      void state.init();
    },

    stop: () => {
      unsubStream?.();
      unsubStream = null;
      unsubSystemState?.();
      unsubSystemState = null;
      mockStream.stop();
    },

    refreshCandles: async (timeframe: Timeframe) => {
      const candles = await mockApi.getHistory(timeframe);
      set({ candles: { ...get().candles, [timeframe]: candles } });
    },
  };
});

/**
 * React hook — subscribes the component to the live stream for its lifetime.
 * Safe under React StrictMode double-mount (stream start is idempotent).
 */
export function useMarketStream(): void {
  const start = useMarketStore((s) => s.start);
  const stop = useMarketStore((s) => s.stop);
  useEffect(() => {
    start();
    return () => stop();
  }, [start, stop]);
}