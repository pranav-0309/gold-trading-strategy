/**
 * XAU/USD Trading System — API Contract.
 *
 * This file is the SINGLE SOURCE OF TRUTH for the interface between the
 * React dashboard and the Python backend (FastAPI + WebSocket), which
 * implements `TradingApi` and emits the `StreamEvent` shapes defined below.
 *
 * Auth: the real client attaches `Authorization: Bearer <token>` to every REST
 * call and passes `?token=` on the WebSocket URL.
 *
 * RULES:
 * - Frontend components must ONLY import types from this file.
 */

// ---------------------------------------------------------------------------
// Market
// ---------------------------------------------------------------------------

/**
 * Intraday trading sessions (GMT-based).
 *
 * `'unknown'` is honest passthrough, not a real session: adopted /
 * externally-opened legs are stored with session `"unknown"` because the
 * opening session was never observed (metadata loss). Never offer it as a
 * session-window choice.
 */
export type TradingSession = 'asian' | 'london' | 'newyork' | 'rollover' | 'unknown';

export const TRADING_SESSIONS: readonly TradingSession[] = [
  'asian',
  'london',
  'newyork',
  'rollover',
] as const;

/**
 * Strategy evaluation method. Resolved per setup in live (edits apply to the
 * next trade) and passed to backtests as an optional override.
 */
export type StrategyMethod =
  | 'multi_agent'
  | 'forecaster_only'
  | 'detector_only'
  | 'fixed_fusion';

export const STRATEGY_METHODS: readonly StrategyMethod[] = [
  'multi_agent',
  'forecaster_only',
  'detector_only',
  'fixed_fusion',
] as const;

export interface Tick {
  /** Broker symbol — "XAUUSD-VIP" on the live feed, not a fixed literal. */
  symbol: string;
  bid: number;
  ask: number;
  /** Unix milliseconds. */
  timestamp: number;
}

export interface Candle {
  /** Unix seconds — bar open time. */
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export type Timeframe = 'M5' | 'M15' | 'H1' | 'H4';

export const TIMEFRAMES: readonly Timeframe[] = ['M5', 'M15', 'H1', 'H4'] as const;

/** Seconds per timeframe bar. */
export const TIMEFRAME_SECONDS: Record<Timeframe, number> = {
  M5: 300,
  M15: 900,
  H1: 3600,
  H4: 14400,
};

// ---------------------------------------------------------------------------
// Account
// ---------------------------------------------------------------------------

export interface AccountSummary {
  balance: number;
  equity: number;
  /** Sum of open position risk as % of equity (cap: openRiskCapPct). */
  openRiskPct: number;
  dailyPnl: number;
  dailyLossCapPct: number;
  drawdownPct: number;
  drawdownGatePct: number;
  openRiskCapPct: number;
}

// ---------------------------------------------------------------------------
// Positions
// ---------------------------------------------------------------------------

export interface Position {
  id: string;
  direction: 'long' | 'short';
  lots: number;
  entry: number;
  sl: number;
  tp: number;
  /** Unix ms. */
  openedAt: number;
  currentPrice: number;
  /** Live-computed USD P&L. */
  pnl: number;
  pnlPct: number;
  /**
   * Owning strategy tag ("session_transition" for the 06:30 strategy, null
   * for adopted / legacy legs). Optional: older payloads omit it.
   */
  method?: string | null;
}

// ---------------------------------------------------------------------------
// Agent pipeline (PRD 5-role pipeline)
// ---------------------------------------------------------------------------

export type AgentName = 'technical' | 'forecast' | 'macro' | 'trader' | 'risk';

export const AGENT_NAMES: readonly AgentName[] = [
  'technical',
  'forecast',
  'macro',
  'trader',
  'risk',
] as const;

export interface AgentStep {
  agent: AgentName;
  /** Model identifier used for this step (e.g. 'claude-sonnet-4', 'timesfm-3.0'). */
  model: string;
  latencyMs: number;
  /** Rationale text produced by the agent. */
  output: string;
  /** Unix ms. */
  timestamp: number;
  /** Estimated USD cost for this step (null when unknown). */
  costUsd?: number | null;
  /** Actual gateway-reported USD cost for this step (null when missing). */
  costUsdActual?: number | null;
  promptTokens?: number;
  completionTokens?: number;
}

export type Bias = 'bullish' | 'bearish' | 'neutral';

export interface ProposedTrade {
  direction: 'long' | 'short';
  entry: number;
  sl: number;
  tp: number;
  lots: number;
}

export interface AgentRun {
  id: string;
  /** Unix ms — when the setup detector triggered this run. */
  triggeredAt: number;
  setup: {
    description: string;
    timeframe: Timeframe;
    bias: Bias;
  };
  steps: AgentStep[];
  outcome: 'trade' | 'pass' | 'veto';
  proposedTrade?: ProposedTrade;
  /** Aggregate latency / token / cost totals for the run (additive). */
  totals?: AgentRunTotals;
}

/** Aggregate latency / token / cost totals for one agent run. */
export interface AgentRunTotals {
  latencyMs?: number;
  promptTokens?: number;
  completionTokens?: number;
  /** Estimated USD cost (null when unknown). */
  costUsd?: number | null;
  /** Actual gateway-reported USD cost (null when missing). */
  costUsdActual?: number | null;
  costSource?: string;
}

// ---------------------------------------------------------------------------
// AI costs (per-call LLM usage + aggregated summaries)
// ---------------------------------------------------------------------------

/** One LLM call record from GET /api/ai-costs. */
export interface LlmUsage {
  /**
   * Mongo `_id` passthrough when the backend sends it (additive, optional —
   * the current server drops `_id` on read, so rows fall back to
   * `generationId` for stable keys).
   */
  id?: string;
  runId: string;
  agent: string;
  model: string;
  promptVersion: string;
  promptTokens: number;
  completionTokens: number;
  totalTokens: number;
  /** Actual gateway-reported USD cost (null when missing — render "—"). */
  costUsd: number | null;
  costSource: string;
  generationId: string | null;
  latencyMs: number;
  /** Unix ms. */
  timestamp: number;
  outcome: string | null;
  errorCode: string | null;
  toolCallCount: number;
}

export interface CostFilter {
  runId?: string;
  agent?: string;
  model?: string;
  /** Unix ms — mapped to the `from` query param. */
  from?: number;
  /** Unix ms — mapped to the `to` query param. */
  to?: number;
  limit?: number;
}

export interface CostSummaryGroup {
  key: string;
  calls: number;
  promptTokens: number;
  completionTokens: number;
  totalTokens: number;
  costUsd: number;
}

export interface CostSummary {
  calls: number;
  promptTokens: number;
  completionTokens: number;
  totalTokens: number;
  costUsd: number;
  count: number;
  groups: CostSummaryGroup[];
  group_by: string;
}

/** Current Vercel AI Gateway credit balance, from GET /api/ai-credits. */
export interface AiCredits {
  /** Remaining credit balance, in USD. */
  balance: number;
  /** Lifetime credits consumed, in USD (upstream field `total_used`). */
  totalUsed: number;
  /** 'gateway' when the upstream read succeeded, 'missing' when degraded. */
  source: string;
  /** Human reason when the upstream read failed; null when healthy. */
  error: string | null;
}

// ---------------------------------------------------------------------------
// Trades (closed — audit trail)
// ---------------------------------------------------------------------------

export interface Trade {
  id: string;
  /** Linked agent run (present when the trade originated from the pipeline). */
  agentRunId?: string;
  direction: 'long' | 'short';
  lots: number;
  entry: number;
  exit: number;
  sl: number;
  tp: number;
  /** Unix ms. */
  openedAt: number;
  /** Unix ms. */
  closedAt: number;
  /** Realized USD P&L. */
  pnl: number;
  rMultiple: number;
  outcome: 'win' | 'loss' | 'breakeven';
  session: TradingSession;
  /** Maximum favorable excursion (USD). */
  mfe: number;
  /** Maximum adverse excursion (USD). */
  mae: number;
  /**
   * Why the position closed (served by the backend). Absent on older
   * payloads — render "—".
   */
  closeReason?: string;
  /**
   * Strategy method that produced the trade (served by the backend). Includes
   * `'session_transition'` for the 06:30 strategy. Absent on older payloads
   * and on adopted/externally-opened legs — render "—".
   */
  method?: StrategyMethod | 'session_transition';
}

export interface TradeFilter {
  from?: number;
  to?: number;
  direction?: 'long' | 'short';
  outcome?: 'win' | 'loss' | 'breakeven';
  session?: TradingSession;
}

export interface AgentRunFilter {
  from?: number;
  to?: number;
  outcome?: 'trade' | 'pass' | 'veto';
}

// ---------------------------------------------------------------------------
// Risk config
// ---------------------------------------------------------------------------

/**
 * Opt-in session-transition momentum strategy. Off by default; additive block.
 * The anchor is configurable (no longer hard-wired to 06:30): the live setup
 * enters at 08:30 broker (05:30 UTC in US summer, 06:30 UTC in winter), TP 872
 * pips, SL 300 pips, 09:15 exit — whichever of TP/stop/exit fires first.
 */
export interface SessionTransitionConfig {
  enabled: boolean;
  /** "HH:MM", broker server clock — the signal window opens here. */
  entryTimeBroker: string;
  /** "HH:MM", broker server clock — hard close time. */
  exitTimeBroker: string;
  /** Skip the day when the 10-minute body is smaller than this × ATR(14, M15). */
  minBodyAtr: number;
  /** Stop loss distance as a multiple of ATR(14, M15). */
  slAtrMultiple: number;
  /** Fixed stop distance in pips (1 pip = $0.01). Set = replaces slAtrMultiple. */
  slPips?: number | null;
  /** Fixed take-profit in pips. Takes precedence over takeProfitR. */
  takeProfitPips?: number | null;
  /** Early-exit take profit in R; null = time exit only. */
  takeProfitR?: number | null;
  /** Jev entry judge decides the side; 'off' = the 10-minute body rule. */
  entryJudgeMode?: 'off' | 'live';
  /** Telegram skip notices. */
  notifySkips: boolean;
}

export interface RiskConfig {
  riskPerTradePct: number;
  dailyLossCapPct: number;
  drawdownGatePct: number;
  coolingOffHours: number;
  /** Minutes to block same-direction entries after a losing trade; 0 disables. */
  sameDirectionLossCooldownMinutes: number;
  openRiskCapPct: number;
  kellyFraction: number;
  trailingStopEnabled: boolean;
  /** Detector long-book switch; off blocks every long-bias setup (long-disabled). */
  allowLongs: boolean;
  /** Enable the counter-trend structure-break path (fade an exhausted trend). */
  counterTrendEnabled: boolean;
  maxPositionPct: number;
  strategyMethod: StrategyMethod;
  /** Jev exit judge: off, shadow (log only), or live (bounded). */
  exitJudgeMode: 'off' | 'shadow' | 'live';
  // Phase 5 knobs (roadmap 5.2-5.4); optional and off/unset by default.
  volatilityTargetDailyPct?: number | null;
  volTargetMinScale?: number;
  volTargetMaxScale?: number;
  kellyFromPwin?: boolean;
  portfolioHeatPct?: number | null;
  perDirectionOpenRiskCapPct?: number | null;
  maxPositionsPerSymbol?: number | null;
  // Phase 7 bandit over primaries (roadmap Phase 7); off by default. The backend
  // emits this key, so keep it on the wire contract + defaults for fidelity.
  primaryWeightMode?: 'off' | 'size';
  /** Second, opt-in strategy — nested block, own position slot. */
  sessionTransition: SessionTransitionConfig;
}

export const DEFAULT_RISK_CONFIG: RiskConfig = {
  riskPerTradePct: 0.5,
  dailyLossCapPct: 4,
  drawdownGatePct: 5,
  coolingOffHours: 24,
  sameDirectionLossCooldownMinutes: 20,
  openRiskCapPct: 3,
  kellyFraction: 0.25,
  trailingStopEnabled: false,
  allowLongs: true,
  counterTrendEnabled: false,
  // Must match backend: 150 is a catastrophe notional guard (roadmap 5.1), far
  // above the risk-based size so riskPerTradePct binds; bound 0..200.
  maxPositionPct: 150,
  strategyMethod: 'detector_only',
  exitJudgeMode: 'off',
  primaryWeightMode: 'off',
  sessionTransition: {
    enabled: false,
    entryTimeBroker: '06:30',
    exitTimeBroker: '07:45',
    minBodyAtr: 0.4,
    slAtrMultiple: 0.75,
    slPips: null,
    takeProfitPips: null,
    takeProfitR: 2,
    entryJudgeMode: 'off',
    notifySkips: true,
  },
};

// ---------------------------------------------------------------------------
// Backtest
// ---------------------------------------------------------------------------

export interface BacktestParams {
  riskPct: number;
  kellyFraction: number;
  sessionWindows: TradingSession[];
  biasTimeframe: Timeframe;
  entryTimeframe: Timeframe;
  trailingStop: boolean;
  /** ISO date strings. */
  dateFrom: string;
  dateTo: string;
  /** ATR period for this run (per-run override of StrategyParams.atr_period). */
  atrPeriod: number;
  /** Auto-fetch missing bars from the broker before running (default on). */
  autoBackfill: boolean;
  /** Strategy evaluation method (defaults to "detector_only" when absent). */
  method?: StrategyMethod;
}

export interface BacktestStats {
  sharpe: number;
  sortino: number;
  maxDrawdownPct: number;
  winRate: number;
  payoffRatio: number;
  totalTrades: number;
  netPnl: number;
  profitFactor: number;
}

export interface EquityPoint {
  /** Unix seconds. */
  t: number;
  equity: number;
  drawdownPct: number;
}

export interface BacktestBackfillPerTf {
  fetched: number;
  reused: number;
}

export interface BacktestBackfill {
  perTf: Record<string, BacktestBackfillPerTf>;
  truncated: boolean;
  errors: string[];
  phase?: string;
  fetchFrom?: Record<string, number>;
}

export interface BacktestProvenance {
  /** Unix seconds — earliest / latest loaded bar across timeframes. */
  historyFrom?: number | null;
  historyTo?: number | null;
  /** Warm-up-extended window start per timeframe (backend dict), or single epoch. */
  fetchFrom?: Record<string, number> | number | null;
  /** "backfill" while the runner is filling gaps (progress < 0.15). */
  phase?: string;
  /** Partial progress fields emitted during the backfill phase. */
  timeframe?: string;
  done?: number;
  total?: number;
  /** Serialized backfill report; null/absent when auto-backfill was off. */
  backfill?: BacktestBackfill | null;
  /** Phase 1: canonical config hash + re-run duplicate marker (single source of truth). */
  config_hash?: string;
  duplicate_of?: string;
  /** Phase 1: fixed-holdout out-of-sample report (metrics on the held-out window). */
  holdout?: BacktestHoldout | null;
  /** Phase 1: OOS distribution summary (mean/P5/... over held-out windows). */
  oos?: Record<string, unknown> | null;
}

export interface BacktestHoldout {
  /** Unix ms — holdout window boundary / bounds. */
  boundary_ms?: number;
  start_ms?: number;
  end_ms?: number;
  /** In-sample vs out-of-sample metric split. */
  in_sample?: Record<string, number> | null;
  out_of_sample?: Record<string, number> | null;
}

export interface BacktestRun {
  id: string;
  params: BacktestParams;
  status: 'queued' | 'running' | 'complete' | 'cancelled' | 'failed';
  /** Present when status is 'failed' (additive Phase 3 extension). */
  error?: { code: string; message: string };
  /** 0..1 — progress of the run. */
  progress: number;
  /** Unix ms. */
  startedAt: number;
  /** Unix ms. */
  finishedAt?: number;
  stats?: BacktestStats;
  equityCurve?: EquityPoint[];
  drawdownCurve?: EquityPoint[];
  trades?: Trade[];
  /** Bar provenance: history range, warm-up fetch window, backfill report. */
  provenance?: BacktestProvenance;
}

// ---------------------------------------------------------------------------
// Config versions
// ---------------------------------------------------------------------------

export interface ConfigDiff {
  param: string;
  from: string | number | boolean;
  to: string | number | boolean;
}

export interface ConfigVersion {
  id: string;
  /** Unix ms. */
  changedAt: number;
  diffs: ConfigDiff[];
  reason: string;
}

// ---------------------------------------------------------------------------
// System state
// ---------------------------------------------------------------------------

export type SystemState = 'running' | 'paused';

// ---------------------------------------------------------------------------
// REST-shaped API interface
// ---------------------------------------------------------------------------

export interface TradingApi {
  getAccountSummary(): Promise<AccountSummary>;
  getPositions(): Promise<Position[]>;
  getHistory(timeframe: Timeframe, limit?: number, before?: number): Promise<Candle[]>;
  getTrades(filter?: TradeFilter): Promise<Trade[]>;
  getAgentRuns(filter?: AgentRunFilter): Promise<AgentRun[]>;
  getAiCosts(filter?: CostFilter): Promise<LlmUsage[]>;
  getAiCostSummary(filter?: CostFilter & { groupBy?: string }): Promise<CostSummary>;
  getAiCredits(): Promise<AiCredits>;
  /**
   * Full run detail for one agent run (GET /api/agent-runs/{id}).
   * The server returns the contract fields plus audit extras (forecast ref,
   * provenance, totals) — passed through, not reshaped. Optional: transports
   * that only serve lists (e.g. the mock) omit it.
   */
  getAgentRun?(id: string): Promise<AgentRun>;
  getRiskConfig(): Promise<RiskConfig>;
  saveRiskConfig(cfg: RiskConfig, reason: string): Promise<ConfigVersion>;
  getConfigVersions(): Promise<ConfigVersion[]>;
  startBacktest(params: BacktestParams): Promise<BacktestRun>;
  getBacktestRun(id: string): Promise<BacktestRun>;
  getBacktestHistory(): Promise<BacktestRun[]>;
  /**
   * Cancel a queued/running backtest (DELETE /api/backtests/{id}).
   * Returns the updated run. 409 when the run is already terminal, 404 when
   * unknown. Optional: list-only transports omit it.
   */
  cancelBacktest?(id: string): Promise<BacktestRun>;
  triggerKillSwitch(): Promise<void>;
  resumeTrading(): Promise<void>;
}

// ---------------------------------------------------------------------------
// WebSocket event shapes
// ---------------------------------------------------------------------------

export interface TickEvent {
  type: 'tick';
  tick: Tick;
}

export interface PositionUpdateEvent {
  type: 'position_update';
  positions: Position[];
  /** The position that just closed (SL/TP hit) — present on close events. */
  closed?: { position: Position; trade: Trade };
}

export interface AgentEvent {
  type: 'agent_event';
  run: AgentRun;
}

export interface AccountSnapshotEvent {
  type: 'account_snapshot';
  account: AccountSummary;
  /** The M5 candle currently forming (live aggregation of ticks). */
  formingCandle: Candle | null;
  /** The most recently completed M5 candle, if one closed since the last snapshot. */
  lastCompletedCandle: Candle | null;
}

export interface SystemStateEvent {
  type: 'system_state';
  state: SystemState;
}

export type StreamEvent =
  | TickEvent
  | PositionUpdateEvent
  | AgentEvent
  | AccountSnapshotEvent
  | SystemStateEvent;

export type StreamHandler = (event: StreamEvent) => void;

// ---------------------------------------------------------------------------
// Auth (Phase 2)
// ---------------------------------------------------------------------------

export interface LoginRequest {
  username: string;
  password: string;
}

export interface LoginResponse {
  token: string;
  /** Unix ms — when the token expires. */
  expiresAt: number;
}

export interface AuthApi {
  login(req: LoginRequest): Promise<LoginResponse>;
}

// ---------------------------------------------------------------------------
// Live loop (Phase 5 — additive only; every shape above is untouched)
// ---------------------------------------------------------------------------

/** Live-loop scheduler state. */
export type LoopState = 'running' | 'halted' | 'stopped';

export interface LoopStatus {
  state: LoopState;
  /** Halt/stop reason, or null while running. */
  reason: string | null;
  heartbeatAgeMs: number;
  cycle: number;
  /** Last closed-bar open time (Unix seconds) per timeframe, null when unseen. */
  lastClosedBar: Record<Timeframe, number | null>;
  openTickets: number;
  parityMismatchCount: number;
  skipCounts: Record<string, number>;
  totalDecisions: number;
  equityDriftWarned: boolean;
  equityDriftPct: number | null;
  pipelineBusy: boolean;
  /** Null when no equity snapshot has been persisted yet. */
  equitySnapshotAgeMs: number | null;
  unavailableStreak: number;
}

export interface LoopApi {
  getLoopStatus(): Promise<LoopStatus>;
  startLoop(): Promise<LoopStatus>;
  stopLoop(reason: string): Promise<LoopStatus>;
}