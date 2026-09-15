/**
 * Mock REST API — implements `TradingApi` from api/contract.ts.
 *
 * Data is generated ONCE at module load into module-level caches; methods
 * resolve after a small artificial delay (10–200ms). Deleted in Phase 6.
 */
import type {
  AccountSummary,
  AgentRun,
  AgentRunFilter,
  BacktestParams,
  BacktestRun,
  Candle,
  ConfigVersion,
  Position,
  RiskConfig,
  SystemState,
  Timeframe,
  Trade,
  TradeFilter,
  TradingApi,
} from '../contract';
import {
  DEFAULT_RISK_CONFIG,
  TIMEFRAMES,
  TRADING_SESSIONS,
} from '../contract';
import {
  computePositionPnl,
  computePositionPnlPct,
  generateAccountSummary,
  generateAgentRunForTrade,
  generateBackgroundAgentRuns,
  generateBacktestRun,
  generateClosedTrades,
  generateConfigVersions,
  generateCandles,
  generateOpenPositions,
  sessionForTime,
} from './generators';

// ---------------------------------------------------------------------------
// Module-level state
// ---------------------------------------------------------------------------

const SEED = 20260914;
const BASE_PRICE = 2650.4;

/** Last M5 close — the live stream continues the walk from here. */
let lastPrice = BASE_PRICE;

const closedTrades: Trade[] = generateClosedTrades(120, { seed: SEED, now: Date.now() });

const agentRuns: AgentRun[] = [
  ...generateBackgroundAgentRuns(85, { seed: SEED + 1, now: Date.now() }),
  ...closedTrades.map((t, i) =>
    generateAgentRunForTrade(t, (SEED + i * 7919) >>> 0),
  ),
].sort((a, b) => b.triggeredAt - a.triggeredAt);

let openPositions: Position[] = generateOpenPositions(2, {
  seed: SEED + 2,
  price: lastPrice,
});

const configState = generateConfigVersions(14, { seed: SEED + 3, now: Date.now() });
const configVersions: ConfigVersion[] = configState.versions;
let currentConfig: RiskConfig = configState.current;

const backtestHistory: BacktestRun[] = [
  generateBacktestRun(
    {
      riskPct: 1,
      kellyFraction: 0.25,
      sessionWindows: [...TRADING_SESSIONS],
      biasTimeframe: 'H4',
      entryTimeframe: 'M15',
      trailingStop: false,
      dateFrom: isoDaysAgo(75),
      dateTo: isoDaysAgo(3),
      atrPeriod: 14,
    },
    { seed: SEED + 11 },
  ),
  generateBacktestRun(
    {
      riskPct: 0.5,
      kellyFraction: 0.25,
      sessionWindows: ['london', 'newyork'],
      biasTimeframe: 'H4',
      entryTimeframe: 'M15',
      trailingStop: true,
      dateFrom: isoDaysAgo(60),
      dateTo: isoDaysAgo(2),
      atrPeriod: 20,
    },
    { seed: SEED + 12 },
  ),
];

let systemState: SystemState = 'running';

/** Monotonic suffix — several positions can close within one tick (same ms). */
let tradeSeq = 0;

// ---------------------------------------------------------------------------
// System-state subscriptions (kill switch / resume) — consumed by stream + store
// ---------------------------------------------------------------------------

type SystemStateListener = (state: SystemState) => void;
const systemStateListeners = new Set<SystemStateListener>();

/** Subscribe to kill-switch / resume state changes. Returns an unsubscribe fn. */
export function onSystemStateChange(cb: SystemStateListener): () => void {
  systemStateListeners.add(cb);
  return () => systemStateListeners.delete(cb);
}

export function getSystemState(): SystemState {
  return systemState;
}

function setSystemState(next: SystemState) {
  if (systemState === next) return;
  systemState = next;
  for (const cb of systemStateListeners) cb(next);
}

// ---------------------------------------------------------------------------
// Internal mutators used by the stream engine (positions close on SL/TP)
// ---------------------------------------------------------------------------

/** Replace the open-position list (stream keeps it in sync with ticks). */
export function setOpenPositions(next: Position[]): void {
  openPositions = next;
}

/** Append a closed trade (stream calls this when SL/TP is hit). */
export function addClosedTrade(trade: Trade, run?: AgentRun): void {
  closedTrades.unshift(trade);
  if (run) agentRuns.unshift(run);
}

/** The stream engine reads this so ticks continue the generated M5 walk. */
export function getMockPrice(): number {
  return lastPrice;
}

export function setMockPrice(p: number): void {
  lastPrice = p;
}

/** Initial account baseline used by the stream for live recompute. */
const baseAccount = generateAccountSummary({ seed: SEED + 4, openPnl: 0 });

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function isoDaysAgo(days: number): string {
  return new Date(Date.now() - days * 86_400_000).toISOString();
}

function delay(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 10 + Math.random() * 190));
}

export function computeAccountSummary(): AccountSummary {
  const openPnl = openPositions.reduce((s, p) => s + p.pnl, 0);
  const equity = round2(baseAccount.balance + openPnl);
  const openRiskUsd = openPositions.reduce((s, p) => {
    const riskPerOz = Math.abs(p.entry - p.sl);
    return s + riskPerOz * p.lots * 100;
  }, 0);
  return {
    balance: round2(baseAccount.balance),
    equity: round2(equity),
    openRiskPct: round2(equity > 0 ? (openRiskUsd / equity) * 100 : 0),
    dailyPnl: round2(baseAccount.dailyPnl + openPnl),
    dailyLossCapPct: 4,
    drawdownPct: round2(
      Math.min(4.9, Math.max(0, baseAccount.drawdownPct - openPnl / 100)),
    ),
    drawdownGatePct: 5,
    openRiskCapPct: 3,
  };
}

function round2(v: number): number {
  return Math.round(v * 100) / 100;
}

// ---------------------------------------------------------------------------
// mockApi — the TradingApi implementation
// ---------------------------------------------------------------------------

export const mockApi: TradingApi = {
  async getAccountSummary(): Promise<AccountSummary> {
    await delay();
    return computeAccountSummary();
  },

  async getPositions(): Promise<Position[]> {
    await delay();
    return openPositions.map((p) => ({ ...p }));
  },

  async getHistory(timeframe: Timeframe): Promise<Candle[]> {
    await delay();
    return generateCandles(timeframe, 500, {
      seed: SEED + (TIMEFRAMES.indexOf(timeframe) + 1) * 104729 + timeframe.length * 7919,
      endPrice: lastPrice,
    });
  },

  async getTrades(filter?: TradeFilter): Promise<Trade[]> {
    await delay();
    if (!filter) return [...closedTrades];
    return closedTrades.filter((t) => {
      if (filter.from != null && t.openedAt < filter.from) return false;
      if (filter.to != null && t.openedAt > filter.to) return false;
      if (filter.direction && t.direction !== filter.direction) return false;
      if (filter.outcome && t.outcome !== filter.outcome) return false;
      if (filter.session && t.session !== filter.session) return false;
      return true;
    });
  },

  async getAgentRuns(filter?: AgentRunFilter): Promise<AgentRun[]> {
    await delay();
    if (!filter) return [...agentRuns];
    return agentRuns.filter((r) => {
      if (filter.from != null && r.triggeredAt < filter.from) return false;
      if (filter.to != null && r.triggeredAt > filter.to) return false;
      if (filter.outcome && r.outcome !== filter.outcome) return false;
      return true;
    });
  },

  async getRiskConfig(): Promise<RiskConfig> {
    await delay();
    return { ...currentConfig };
  },

  async saveRiskConfig(cfg: RiskConfig, reason: string): Promise<ConfigVersion> {
    await delay();
    const diffs: ConfigVersion['diffs'] = [];
    for (const key of Object.keys(cfg) as (keyof RiskConfig)[]) {
      if (currentConfig[key] !== cfg[key]) {
        diffs.push({
          param: key,
          from: currentConfig[key],
          to: cfg[key],
        });
      }
    }
    currentConfig = { ...cfg };
    const version: ConfigVersion = {
      id: `cfg-live-${Date.now().toString(36)}`,
      changedAt: Date.now(),
      diffs,
      reason: reason || 'Manual change from settings panel',
    };
    configVersions.unshift(version);
    return version;
  },

  async getConfigVersions(): Promise<ConfigVersion[]> {
    await delay();
    return [...configVersions];
  },

  async startBacktest(params: BacktestParams): Promise<BacktestRun> {
    await delay();
    const run: BacktestRun = {
      id: `bt-live-${Date.now().toString(36)}`,
      params,
      status: 'queued',
      progress: 0,
      startedAt: Date.now(),
    };
    backtestHistory.unshift(run);
    return { ...run };
  },

  async getBacktestRun(id: string): Promise<BacktestRun> {
    await delay();
    const run = backtestHistory.find((r) => r.id === id);
    if (!run) throw new Error(`Backtest run not found: ${id}`);
    return { ...run };
  },

  async getBacktestHistory(): Promise<BacktestRun[]> {
    await delay();
    return backtestHistory.map((r) => ({ ...r }));
  },

  async triggerKillSwitch(): Promise<void> {
    await delay();
    setSystemState('paused');
  },

  async resumeTrading(): Promise<void> {
    await delay();
    setSystemState('running');
  },
};

/** Live position P&L recompute — shared by the stream engine. */
export function recomputePositions(price: number): Position[] {
  openPositions = openPositions.map((p) => ({
    ...p,
    currentPrice: price,
    pnl: computePositionPnl(p.direction, p.entry, price, p.lots),
    pnlPct: computePositionPnlPct(p.direction, p.entry, price),
  }));
  return openPositions;
}

/** Session helper re-export so the stream doesn't import generators directly. */
export { sessionForTime };

/** Default config for the settings editor. */
export { DEFAULT_RISK_CONFIG };

/** Close an open position at `exitPrice`; the caller records the trade. */
export function closePosition(position: Position, exitPrice: number): Trade {
  openPositions = openPositions.filter((p) => p.id !== position.id);
  const pnl = computePositionPnl(position.direction, position.entry, exitPrice, position.lots);
  const riskUsd = Math.abs(position.entry - position.sl) * position.lots * 100;
  const trade: Trade = {
    id: `trade-live-${Date.now().toString(36)}-${++tradeSeq}`,
    agentRunId: undefined,
    direction: position.direction,
    lots: position.lots,
    entry: position.entry,
    exit: exitPrice,
    sl: position.sl,
    tp: position.tp,
    openedAt: position.openedAt,
    closedAt: Date.now(),
    pnl,
    rMultiple: round2(riskUsd > 0 ? pnl / riskUsd : 0),
    outcome: pnl > 5 ? 'win' : pnl < -5 ? 'loss' : 'breakeven',
    session: sessionForTime(position.openedAt),
    mfe: Math.abs(pnl),
    mae: Math.abs(pnl) * 0.5,
  };
  return trade;
}