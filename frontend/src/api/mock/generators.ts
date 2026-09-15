/**
 * Mock data factories — seeded, reproducible fake data for the Phase 1 frontend.
 *
 * Everything here is deleted in Phase 6. Only `store/*` modules may import from
 * `api/mock/*`; components import types from `api/contract.ts` only.
 *
 * Determinism: all factories accept a numeric seed and use mulberry32 (via
 * `createSeed`) so any dataset can be regenerated exactly.
 */
import type {
  AgentRun,
  AgentStep,
  BacktestParams,
  BacktestRun,
  BacktestStats,
  Bias,
  Candle,
  ConfigVersion,
  EquityPoint,
  Position,
  ProposedTrade,
  RiskConfig,
  Timeframe,
  Trade,
  TradingSession,
  AccountSummary,
  AgentName,
} from '../contract';
import { DEFAULT_RISK_CONFIG, TIMEFRAME_SECONDS } from '../contract';
import { sessionForHourUtc } from '../../lib/session';

// ---------------------------------------------------------------------------
// Seeded PRNG (mulberry32)
// ---------------------------------------------------------------------------

export type Prng = () => number;

/** Create a deterministic PRNG from an integer seed. */
export function createSeed(seed: number): Prng {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const rand = (rng: Prng, min: number, max: number) => min + rng() * (max - min);
const randInt = (rng: Prng, min: number, max: number) =>
  Math.floor(rand(rng, min, max + 1));
const pick = <T>(rng: Prng, arr: readonly T[]): T =>
  arr[Math.floor(rng() * arr.length)];
const round = (v: number, d = 2) => Math.round(v * 10 ** d) / 10 ** d;

// ---------------------------------------------------------------------------
// Sessions
// ---------------------------------------------------------------------------

/** Re-export of the canonical GMT-hour -> session mapping. */
export const sessionForHour = sessionForHourUtc;

export function sessionForTime(ms: number): TradingSession {
  return sessionForHourUtc(new Date(ms).getUTCHours());
}

/** Relative volatility multiplier per session (Asian calm, London/NY active). */
export const SESSION_VOLATILITY: Record<TradingSession, number> = {
  asian: 0.55,
  london: 1.3,
  newyork: 1.45,
  rollover: 0.25,
};

// ---------------------------------------------------------------------------
// Candles
// ---------------------------------------------------------------------------

/** Base per-bar sigma (USD) per timeframe before session scaling. */
const BASE_VOL: Record<Timeframe, number> = {
  M5: 0.9,
  M15: 1.5,
  H1: 2.9,
  H4: 5.6,
};

const DAY_MS = 86_400_000;

/**
 * Seeded random-walk candles ending (last close) exactly at `endPrice`.
 * Volatility varies by the GMT hour of each bar (session regime).
 */
export function generateCandles(
  timeframe: Timeframe,
  count: number,
  opts: { seed: number; endPrice: number; endTime?: number },
): Candle[] {
  const rng = createSeed(opts.seed);
  const sec = TIMEFRAME_SECONDS[timeframe];
  const endMs = opts.endTime ?? Date.now();
  const lastOpen = Math.floor((endMs - sec * 1000) / (sec * 1000)) * sec; // last completed bar
  const candles: Candle[] = [];
  let price = 2650;
  for (let i = count - 1; i >= 0; i--) {
    const open = lastOpen - i * sec;
    const volFactor = SESSION_VOLATILITY[sessionForHour(new Date(open * 1000).getUTCHours())];
    const vol = BASE_VOL[timeframe] * volFactor;
    const openPrice = price;
    const drift = (rng() - 0.48) * vol * 0.35;
    const close = openPrice + (rng() - 0.5) * 2 * vol + drift;
    const high = Math.max(openPrice, close) + rng() * vol * 0.55;
    const low = Math.min(openPrice, close) - rng() * vol * 0.55;
    const volume = Math.round(rand(rng, 380, 900) * (0.4 + 0.6 * volFactor));
    candles.push({
      time: open,
      open: round(openPrice),
      high: round(high),
      low: round(low),
      close: round(close),
      volume,
    });
    price = close;
  }
  // Shift the whole series so the final close equals the requested anchor.
  const delta = opts.endPrice - candles[candles.length - 1].close;
  if (delta !== 0) {
    for (const c of candles) {
      c.open = round(c.open + delta);
      c.high = round(c.high + delta);
      c.low = round(c.low + delta);
      c.close = round(c.close + delta);
    }
  }
  return candles;
}

// ---------------------------------------------------------------------------
// Positions
// ---------------------------------------------------------------------------

/** USD P&L for a gold position: $1/oz move = $100 per 1.0 lot (100 oz). */
export function computePositionPnl(
  direction: 'long' | 'short',
  entry: number,
  price: number,
  lots: number,
): number {
  const delta = direction === 'long' ? price - entry : entry - price;
  return round(delta * lots * 100, 2);
}

export function computePositionPnlPct(
  direction: 'long' | 'short',
  entry: number,
  price: number,
): number {
  const delta = direction === 'long' ? price - entry : entry - price;
  return round((delta / entry) * 100, 3);
}

/** 0..3 plausible open positions around the current price. */
export function generateOpenPositions(
  count: number,
  opts: { seed: number; price: number; now?: number },
): Position[] {
  const rng = createSeed(opts.seed);
  const now = opts.now ?? Date.now();
  const positions: Position[] = [];
  for (let i = 0; i < count; i++) {
    const direction: 'long' | 'short' = rng() > 0.45 ? 'long' : 'short';
    const atr = rand(rng, 8, 15);
    const entry = round(opts.price + (rng() - 0.5) * 2 * atr * 1.5);
    const slDist = atr * rand(rng, 0.9, 1.6);
    const tpDist = atr * rand(rng, 1.4, 2.6);
    const sl = round(direction === 'long' ? entry - slDist : entry + slDist);
    const tp = round(direction === 'long' ? entry + tpDist : entry - tpDist);
    const lots = round(randInt(rng, 1, 50) * 0.01);
    const openedAt = now - randInt(rng, 15, 240) * 60_000 - i * 3_600_000;
    positions.push({
      id: `pos-${(opts.seed % 1000)}-${i}`,
      direction,
      lots,
      entry,
      sl,
      tp,
      openedAt,
      currentPrice: opts.price,
      pnl: computePositionPnl(direction, entry, opts.price, lots),
      pnlPct: computePositionPnlPct(direction, entry, opts.price),
    });
  }
  return positions;
}

// ---------------------------------------------------------------------------
// Agent runs — rationale text pools
// ---------------------------------------------------------------------------

const MODELS: Record<AgentName, string> = {
  technical: 'claude-sonnet-4.5',
  forecast: 'timesfm-3.0-330m',
  macro: 'gpt-5.2-mini',
  trader: 'claude-sonnet-4.5',
  risk: 'risk-engine/deterministic',
};

const LATENCY_RANGES: Record<AgentName, [number, number]> = {
  technical: [400, 1800],
  forecast: [900, 3500],
  macro: [600, 2200],
  trader: [800, 3000],
  risk: [4, 40],
};

const SETUP_DESCRIPTIONS = [
  'H4 bullish EMA structure + M15 rejection at 2,655 retest',
  'Bearish H4 lower-highs + RSI divergence on M15',
  'Range compression breakout attempt, London open',
  'EMA50 pullback continuation, M15 inside bar',
  'Key-level rejection setup at 2,668 (H4 confluence)',
  'Post-NFP retracement continuation',
  'NY-session momentum extension off the London high',
] as const;

const TECHNICAL_BULLISH = [
  'H4 bias intact: price holding above the 20/50 EMA cluster (2,648–2,651), EMA20 crossed above EMA50 twelve bars ago. RSI(14) at 58 on H1 — constructive, not overbought. M15 printed a bullish engulfing at the 2,655 retest.',
  'M15 setup confirmed: 38.2% retracement of the H1 leg held, RSI recycled from 62 back to 51, hammer rejected the level. EMA alignment bullish on M15, structure making higher lows.',
  'Trend continuation: EMA20/50 on M15 fanning upward, price pulled back to EMA50 and compressed into an inside bar. RSI holding above 50 across M15/H1 — healthy pullback, not exhaustion.',
];
const TECHNICAL_BEARISH = [
  'Structure bearish on H4: lower highs at 2,672 and 2,664, EMA20 capped price twice. RSI diverging — marginal new high while RSI printed 49 vs 56 prior. Watching 2,646 midpoint for a rejection candle.',
  'M15 rejection printed at the H4 level: long upper wick, close back below EMA20, RSI rolling over from 68. Sellers defended the level on the second tap.',
  'Downside break of the London range low with expansion — EMA20/50 turning down on M15, RSI at 41 and falling. No bullish divergence on lower timeframes.',
];
const TECHNICAL_NEUTRAL = [
  'Range day so far: price compressed between 2,644 and 2,652 since the London open, EMA20/50 flat and intertwined. RSI mid-50s on all timeframes — no directional edge yet.',
  'Approaching key level from below: 2,668 is the confluence of the H4 upper band and Friday\u2019s high. RSI at 71 on M15 — extended. Need a clean rejection wick as the trigger.',
  'Mixed picture: H4 structure leans bullish but M15 shows distribution at the highs with three consecutive lower closes. Waiting for the level to resolve.',
];

const FORECAST_BULLISH = [
  'TimesFM point forecast for the next 4 H1 bars: 2,658.4 (+0.35%). 80% interval [2,652.1, 2,664.9]. DXY joint forecast mildly soft — consistent with the upside skew.',
  'TimesFM + DXY joint forecast: dollar softness expected over the next 6–8 hours (DXY -0.2% point), gold point 2,656.8 (+0.28%). Cross-asset coherence supports the long bias; quantile mass concentrated above spot.',
];
const FORECAST_BEARISH = [
  'TimesFM skews bearish: point 2,641.8 (-0.4%), 80% interval [2,634.0, 2,650.2], lower-quantile mass heavier. Forecast aligns with the H4 lower-high structure.',
  'TimesFM + DXY joint forecast: dollar strength expected (DXY +0.25% point), gold point 2,645.9 (-0.22%). Upper quantiles capped at 2,653 — model sees limited upside room.',
];
const FORECAST_NEUTRAL = [
  'TimesFM point forecast flat: 2,650.2 (+0.02%), tight 80% interval [2,646.8, 2,653.9]. Model sees mean-reversion dominating — no directional conviction.',
  'Quantile spread widened sharply vs. last run (80% interval now $19 wide vs $11) — model flagging regime uncertainty around the upcoming data print. Directional signal weak; treat as low confidence.',
  'Point forecast 2,656.1 but the 50% interval straddles current price — model effectively undecided below the surface. Upside tail (+2\u03c3 at 2,669) coincides with the H4 level.',
];

const MACRO_POOL = [
  'Calendar: NFP lands in 2h15m — historical gold ATR around NFP is ~2.5x baseline. Currents headlines mixed: "Fed officials signal patience" (dovish) vs. "Retail sales beat estimates" (hawkish). Net sentiment -0.1, effectively neutral.',
  'FOMC minutes release in 3 hours. Pre-positioning flows visible: gold bid into the event, headlines citing "sticky inflation concerns" (net sentiment +0.3). The event window itself is blocked by the calendar filter.',
  'CPI printed hotter than expected 40 minutes ago — headlines uniformly hawkish (net sentiment -0.6), dollar indices spiking. Gold gapped $6 down on the release; post-event volatility elevated, needs ~90 minutes to settle.',
  'Quiet macro day: no tier-1 releases in the next 12 hours, Currents sentiment +0.15 (mildly positive, low headline volume). Geopolitical wires quiet. Green light from the macro side.',
  'Headlines turning risk-off: "Middle East tensions escalate" driving safe-haven bids — net gold sentiment +0.45 and rising over the last 90 minutes. No calendar events until tomorrow\u2019s London fix.',
  'Central-bank speak risk: two Fed heads on the tape this afternoon. A similar cluster last week produced a $9 range expansion. Sentiment currently neutral; treat the pre-speech window with reduced size.',
];

const TRADER_LONG = [
  'Inputs aligned: H4 bullish structure, TimesFM upside skew, macro green light. Proposing long at market, SL one ATR below structure, TP at the H4 level. Size per 1% risk with Kelly \u00bc scaling.',
  'Longing the EMA50 pullback: technical continuation, forecast mildly supportive, calendar clear. Entry at the retest, SL below the swing, TP at the range high. Full 1% risk — no adjustment needed.',
];
const TRADER_SHORT = [
  'Shorting the rejection at the H4 level: bearish structure, TimesFM bearish skew, dollar strength forecast. Entry on the wick close, SL above the high, TP at the range midpoint. 1% risk, drawdown-adjusted.',
  'Inputs aligned short: lower-highs sequence, forecast quantiles capped, macro headlines hawkish. Proposing short at market, SL above the last high, TP at the London low. Size per 1% risk.',
];
const TRADER_PASS = [
  'Technical and forecast inputs conflict: structure is bullish but TimesFM\u2019s interval straddles price and macro flags event risk in under two hours. Expected value unclear — standing down.',
  'Setup requires a confirmed rejection candle at the level; price hasn\u2019t reached it yet. Entering early degrades the historical edge. Passing — will re-arm on the next trigger.',
  'All three analyst inputs are aligned, but the entry is 1.4 ATR away and session liquidity is thinning (rollover in 40m). Better to wait for London. Pass.',
  'Kelly-adjusted size after the recent losing streak comes out at 0.02 lots — expected payoff (~$18) doesn\u2019t justify managing the position through rollover. Pass.',
];
const RISK_OK = [
  'Gate check passed: 1% risk on current equity is well inside limits. Open risk after entry stays under the 3% cap, daily P&L positive, drawdown far from the 5% gate. Size approved as proposed.',
  'Approved with adjustment: Kelly \u00bc on current stats (58% win, 1.4 payoff) suggests slightly larger; the volatility ceiling caps it back down. SL distance confirmed within the max-position limit. Trade cleared.',
];
const RISK_VETO = [
  'VETO — proposed risk would take total open risk above the 3% open-risk cap with two positions already live. Trade rejected; no partial sizing on correlated gold exposure.',
  'VETO — daily P&L is -3.1% and this trade\u2019s full risk could breach the 4% daily loss cap on a stop-out. Trading halts for the day per policy.',
  'VETO — drawdown sits at 4.6%, one adverse trade from the 5% gate. Cooling-off protocol applies; re-evaluation after 24h.',
];
const RISK_PASS_LOG = [
  'No trade to gate — logging the pass decision with full analyst context for the audit trail. Pipeline closed cleanly.',
];

function makeProposedTrade(
  rng: Prng,
  price: number,
  direction: 'long' | 'short',
): ProposedTrade {
  const atr = rand(rng, 8, 15);
  const entry = round(price);
  const slDist = atr * rand(rng, 0.9, 1.4);
  const tpDist = atr * rand(rng, 1.5, 2.6);
  return {
    direction,
    entry,
    sl: round(direction === 'long' ? entry - slDist : entry + slDist),
    tp: round(direction === 'long' ? entry + tpDist : entry - tpDist),
    lots: round(randInt(rng, 4, 30) * 0.01),
  };
}

interface BuildRunOpts {
  seed: number;
  price: number;
  outcome?: 'trade' | 'pass' | 'veto';
  direction?: 'long' | 'short';
  setup?: { description: string; timeframe: Timeframe; bias: Bias };
  proposedTrade?: ProposedTrade;
}

function buildAgentRun(now: number, opts: BuildRunOpts): AgentRun {
  const rng = createSeed(opts.seed);
  const direction = opts.direction ?? (rng() > 0.5 ? 'long' : 'short');
  const outcome =
    opts.outcome ?? (() => {
      const r = rng();
      if (r < 0.35) return 'trade' as const;
      if (r < 0.8) return 'pass' as const;
      return 'veto' as const;
    })();
  const bias: Bias = outcome === 'pass' ? 'neutral' : direction === 'long' ? 'bullish' : 'bearish';
  const setup = opts.setup ?? {
    description: pick(rng, SETUP_DESCRIPTIONS),
    timeframe: pick(rng, ['M15', 'M15', 'M15', 'M5', 'H1'] as const),
    bias,
  };
  const proposedTrade =
    outcome === 'pass'
      ? undefined
      : opts.proposedTrade ?? makeProposedTrade(rng, opts.price, direction);

  const outputs: Record<AgentName, string> = {
    technical:
      outcome === 'pass'
        ? pick(rng, TECHNICAL_NEUTRAL)
        : direction === 'long'
          ? pick(rng, TECHNICAL_BULLISH)
          : pick(rng, TECHNICAL_BEARISH),
    forecast:
      outcome === 'pass'
        ? pick(rng, FORECAST_NEUTRAL)
        : direction === 'long'
          ? pick(rng, FORECAST_BULLISH)
          : pick(rng, FORECAST_BEARISH),
    macro: pick(rng, MACRO_POOL),
    trader:
      outcome === 'pass'
        ? pick(rng, TRADER_PASS)
        : direction === 'long'
          ? pick(rng, TRADER_LONG)
          : pick(rng, TRADER_SHORT),
    risk:
      outcome === 'trade'
        ? pick(rng, RISK_OK)
        : outcome === 'veto'
          ? pick(rng, RISK_VETO)
          : pick(rng, RISK_PASS_LOG),
  };

  let t = now;
  const steps: AgentStep[] = (Object.keys(MODELS) as AgentName[]).map((agent) => {
    const [lo, hi] = LATENCY_RANGES[agent];
    const latencyMs = randInt(rng, lo, hi);
    t += latencyMs + randInt(rng, 120, 600); // orchestration overhead
    return {
      agent,
      model: MODELS[agent],
      latencyMs,
      output: outputs[agent],
      timestamp: t,
    };
  });

  return {
    id: `run-${now}-${(opts.seed % 100000).toString(36)}`,
    triggeredAt: now,
    setup,
    steps,
    outcome,
    proposedTrade,
  };
}

/** Fresh 5-step agent run. Outcome weighted ~35% trade / 45% pass / 20% veto. */
export function generateAgentRun(
  now: number,
  opts?: { seed?: number; price?: number },
): AgentRun {
  return buildAgentRun(now, {
    seed: opts?.seed ?? (now ^ 0x5f3759df) >>> 0,
    price: opts?.price ?? 2650,
  });
}

/** Agent run linked to a closed trade — outcome always 'trade', proposal matches. */
export function generateAgentRunForTrade(trade: Trade, seed: number): AgentRun {
  const run = buildAgentRun(trade.openedAt - 45_000, {
    seed,
    price: trade.entry,
    outcome: 'trade',
    direction: trade.direction,
    proposedTrade: {
      direction: trade.direction,
      entry: trade.entry,
      sl: trade.sl,
      tp: trade.tp,
      lots: trade.lots,
    },
  });
  return { ...run, id: trade.agentRunId ?? run.id };
}

// ---------------------------------------------------------------------------
// Closed trades
// ---------------------------------------------------------------------------

/**
 * ~120 closed trades spanning 3 months, ~62% win rate, R multiples in [-1, +3].
 * Each trade carries an agentRunId that rest.ts links to a generated run.
 */
export function generateClosedTrades(
  count: number,
  opts?: { seed?: number; now?: number },
): Trade[] {
  const rng = createSeed(opts?.seed ?? 4242);
  const now = opts?.now ?? Date.now();
  const trades: Trade[] = [];
  for (let i = 0; i < count; i++) {
    const openedAt = now - rand(rng, 0.2, 90) * DAY_MS;
    const direction: 'long' | 'short' = rng() > 0.5 ? 'long' : 'short';
    const entry = round(2650 + (rng() - 0.5) * 60);
    const slDist = rand(rng, 8, 15);
    const tpDist = slDist * rand(rng, 1.2, 2.6);
    const sl = round(direction === 'long' ? entry - slDist : entry + slDist);
    const tp = round(direction === 'long' ? entry + tpDist : entry - tpDist);
    const u = rng();
    let rMultiple: number;
    if (u < 0.62) rMultiple = round(0.3 + rng() * rng() * 2.7, 2); // right-skewed win
    else if (u < 0.97) rMultiple = -round(0.15 + rng() * 0.85, 2); // loss, mostly < 1R
    else rMultiple = round((rng() - 0.5) * 0.1, 2); // breakeven
    const outcome = rMultiple > 0.05 ? 'win' : rMultiple < -0.05 ? 'loss' : 'breakeven';
    const riskUsd = rand(rng, 180, 300);
    const pnl = round(rMultiple * riskUsd, 2);
    const lots = round(randInt(rng, 4, 40) * 0.01);
    const closedAt = openedAt + randInt(rng, 20, 360) * 60_000;
    const exit = round(
      direction === 'long' ? entry + rMultiple * slDist : entry - rMultiple * slDist,
    );
    const mfe =
      outcome === 'win'
        ? round(Math.abs(pnl) * rand(rng, 1.0, 1.6), 2)
        : round(riskUsd * rand(rng, 0, 0.5), 2);
    const mae =
      outcome === 'loss'
        ? round(Math.abs(pnl) * rand(rng, 0.9, 1.3), 2)
        : round(riskUsd * rand(rng, 0.1, 0.7), 2);
    trades.push({
      id: `trade-${(opts?.seed ?? 0) % 1000}-${i.toString().padStart(3, '0')}`,
      agentRunId: `run-t-${(opts?.seed ?? 0) % 1000}-${i.toString().padStart(3, '0')}`,
      direction,
      lots,
      entry,
      exit,
      sl,
      tp,
      openedAt: Math.round(openedAt),
      closedAt,
      pnl,
      rMultiple,
      outcome,
      session: sessionForTime(openedAt),
      mfe,
      mae,
    });
  }
  return trades.sort((a, b) => b.closedAt - a.closedAt);
}

/** Background (no-trade) agent runs to fill the audit log. */
export function generateBackgroundAgentRuns(
  count: number,
  opts: { seed: number; now?: number },
): AgentRun[] {
  const rng = createSeed(opts.seed);
  const now = opts.now ?? Date.now();
  const runs: AgentRun[] = [];
  for (let i = 0; i < count; i++) {
    const t = now - rand(rng, 0.2, 90) * DAY_MS;
    const outcome = rng() < 0.72 ? 'pass' : 'veto';
    runs.push(
      buildAgentRun(Math.round(t), {
        seed: (opts.seed + i * 7919) >>> 0,
        price: 2650,
        outcome,
      }),
    );
  }
  return runs;
}

// ---------------------------------------------------------------------------
// Account
// ---------------------------------------------------------------------------

export function generateAccountSummary(
  opts?: { seed?: number; balance?: number; openPnl?: number; openRiskPct?: number },
): AccountSummary {
  const rng = createSeed(opts?.seed ?? 77);
  const balance = round(opts?.balance ?? rand(rng, 24_500, 25_600), 2);
  const openPnl = opts?.openPnl ?? round((rng() - 0.45) * 260, 2);
  return {
    balance,
    equity: round(balance + openPnl, 2),
    openRiskPct: round(opts?.openRiskPct ?? rand(rng, 0, 2.4), 2),
    dailyPnl: round((rng() - 0.5) * 340, 2),
    dailyLossCapPct: 4,
    drawdownPct: round(rand(rng, 0, 3), 2),
    drawdownGatePct: 5,
    openRiskCapPct: 3,
  };
}

// ---------------------------------------------------------------------------
// Config versions
// ---------------------------------------------------------------------------

const CONFIG_PARAM_POOL = [
  { param: 'riskPerTradePct', values: [0.5, 0.75, 1, 1.5] },
  { param: 'dailyLossCapPct', values: [3, 4, 5] },
  { param: 'drawdownGatePct', values: [4, 5, 6] },
  { param: 'coolingOffHours', values: [12, 24, 48] },
  { param: 'openRiskCapPct', values: [2, 3, 4] },
  { param: 'kellyFraction', values: [0.1, 0.25, 0.5] },
  { param: 'trailingStopEnabled', values: [true, false] },
  { param: 'atrPeriod', values: [10, 14, 20] },
  { param: 'maxPositionPct', values: [2, 3, 4] },
] as const;

const CONFIG_REASONS = [
  'Tightening risk after consecutive loss days',
  'Operator review after drawdown gate breach',
  'Experimenting with wider stops for news regimes',
  'Reverting toward defaults after evaluation window',
  'Reducing Kelly after win-rate dropped below 55%',
  'Relaxed slightly after two positive weeks',
] as const;

/**
 * Plausible risk-config change history. Returns the versions AND the config
 * state they produce (rest.ts serves that as the "current" config).
 */
export function generateConfigVersions(
  count: number,
  opts: { seed: number; now?: number },
): { versions: ConfigVersion[]; current: RiskConfig } {
  const rng = createSeed(opts.seed);
  const now = opts.now ?? Date.now();
  const cfg: RiskConfig = { ...DEFAULT_RISK_CONFIG };
  // Ages first, so the oldest version carries the largest age. The chain is then
  // applied oldest -> newest, which makes every `from` the previous `to`.
  const agesMs: number[] = [];
  let ageMs = 0;
  for (let i = 0; i < count; i++) {
    ageMs += rand(rng, 3, 12) * DAY_MS;
    agesMs.push(ageMs);
  }
  const chronological: ConfigVersion[] = [];
  for (let i = 0; i < count; i++) {
    const nDiffs = rng() < 0.7 ? 1 : 2;
    const diffs: ConfigVersion['diffs'] = [];
    for (let d = 0; d < nDiffs; d++) {
      const p = CONFIG_PARAM_POOL[Math.floor(rng() * CONFIG_PARAM_POOL.length)];
      const key = p.param as keyof RiskConfig;
      if (diffs.some((x) => x.param === p.param)) continue;
      const from = cfg[key] as number | boolean;
      const candidates = p.values.filter((v) => v !== from);
      if (candidates.length === 0) continue;
      const to = candidates[Math.floor(rng() * candidates.length)] as number | boolean;
      (cfg[key] as number | boolean) = to;
      diffs.push({ param: p.param, from, to });
    }
    if (diffs.length === 0) continue;
    chronological.push({
      id: `cfg-${(opts.seed % 1000)}-${i}`,
      changedAt: Math.round(now - agesMs[count - 1 - i]),
      diffs,
      reason: pick(rng, CONFIG_REASONS),
    });
  }
  return { versions: chronological.reverse(), current: cfg };
}

// ---------------------------------------------------------------------------
// Backtest — full simulation, stats computed from generated series
// ---------------------------------------------------------------------------

const START_EQUITY = 25_000;
const MAX_HOLD_MINUTES = 300;
/** R-multiple shape: 58–62% win rate, payoff ~1.2–1.6, rare right-tail runner. */
const WIN_FLOOR_R = 0.1;
const WIN_SCALE_R = 0.35;
const TAIL_PROB = 0.02;
const TAIL_R_MIN = 7;
const TAIL_R_MAX = 12;
const LOSS_R_MIN = 0.25;
const LOSS_R_MAX = 0.45;

export function generateBacktestRun(
  params: BacktestParams,
  opts: { seed: number; now?: number },
): BacktestRun {
  const rng = createSeed(opts.seed);
  const now = opts.now ?? Date.now();
  const from = Math.floor(new Date(params.dateFrom).getTime() / 1000);
  const to = Math.floor(new Date(params.dateTo).getTime() / 1000);
  const totalDays = Math.max(1, (to - from) / 86_400);
  const riskUsd = START_EQUITY * (params.riskPct / 100);

  // --- Trades first: count scales with the requested range (~80 for the default
  // ~72-day window), each placed inside [from, to]. ---
  const tradeCount = Math.min(250, Math.max(10, Math.round(totalDays / 0.9)));
  const targetWinRate = rand(rng, 0.58, 0.62);
  // Consume the exact number of wins up front so the realised rate binds to the
  // target regardless of how the branch draws are ordered.
  let winsLeft = Math.round(tradeCount * targetWinRate);
  let tradesLeft = tradeCount;
  const trades: Trade[] = [];
  let priceWalk = 2650;
  // Keep every entry far enough from `dateTo` that its holding period still closes
  // inside the window, so the whole ledger is reflected in the equity curve.
  const latestOpenSec = Math.max(from + 1, to - MAX_HOLD_MINUTES * 60);
  for (let i = 0; i < tradeCount; i++) {
    const openedAt = Math.round(rand(rng, from, latestOpenSec) * 1000);
    const direction: 'long' | 'short' = rng() > 0.48 ? 'long' : 'short';
    priceWalk += (rng() - 0.5) * 6;
    const entry = round(priceWalk);
    const slDist = rand(rng, 8, 15);
    const tpDist = slDist * rand(rng, 1.4, 2.4);
    const winRoll = rng();
    // Both branches use u1/u2/u3, so the PRNG advances identically either way.
    const u1 = rng();
    const u2 = rng();
    const u3 = rng();
    const win = winRoll < winsLeft / tradesLeft;
    if (win) winsLeft--;
    tradesLeft--;
    const rMultiple = win
      ? round(
          WIN_FLOOR_R +
            u1 * WIN_SCALE_R +
            (u2 < TAIL_PROB ? TAIL_R_MIN + (u2 / TAIL_PROB) * (TAIL_R_MAX - TAIL_R_MIN) : 0),
          2,
        )
      : -round(LOSS_R_MIN + u3 * (LOSS_R_MAX - LOSS_R_MIN), 2);
    const pnl = round(rMultiple * riskUsd, 2);
    const closedAt = openedAt + randInt(rng, 25, MAX_HOLD_MINUTES) * 60_000;
    // A winner's runner exit is its filled target; a loser's target stays untouched.
    const exitPrice = round(
      direction === 'long' ? entry + rMultiple * slDist : entry - rMultiple * slDist,
    );
    const mfe = win ? round(Math.abs(pnl) * rand(rng, 1.0, 1.5), 2) : round(riskUsd * rand(rng, 0, 0.4), 2);
    const mae = win ? round(riskUsd * rand(rng, 0.1, 0.6), 2) : round(Math.abs(pnl) * rand(rng, 0.9, 1.2), 2);
    trades.push({
      id: `bt-${(opts.seed % 10000)}-${i.toString().padStart(3, '0')}`,
      direction,
      lots: round(Math.max(0.01, riskUsd / (slDist * 100)), 2),
      entry,
      exit: exitPrice,
      sl: round(direction === 'long' ? entry - slDist : entry + slDist),
      tp: win
        ? exitPrice
        : round(direction === 'long' ? entry + tpDist : entry - tpDist),
      openedAt,
      closedAt,
      pnl,
      rMultiple,
      outcome: rMultiple > 0.05 ? 'win' : rMultiple < -0.05 ? 'loss' : 'breakeven',
      session: sessionForTime(openedAt),
      mfe,
      mae,
    });
  }
  trades.sort((a, b) => a.closedAt - b.closedAt);

  // --- Equity curve built FROM the trade ledger (self-consistent) ---
  // Between closed trades the curve meanders slightly (open P&L noise); each
  // trade's P&L is applied as a step at its close time.
  const POINTS_PER_DAY = 12;
  const pointCount = Math.max(2, Math.round(totalDays * POINTS_PER_DAY));
  const equityCurve: EquityPoint[] = new Array(pointCount);
  let e = START_EQUITY;
  let tradeIdx = 0;
  let peak = START_EQUITY;
  let maxDd = 0;
  const noise = 0.0006; // small intratrade equity noise
  for (let i = 0; i < pointCount; i++) {
    const t = Math.round(from + ((to - from) * i) / (pointCount - 1));
    // Apply every trade that closed at or before this point.
    while (tradeIdx < trades.length && trades[tradeIdx].closedAt <= t * 1000) {
      e += trades[tradeIdx].pnl;
      tradeIdx++;
    }
    e = e * (1 + (rng() - 0.5) * 2 * noise);
    peak = Math.max(peak, e);
    const dd = ((peak - e) / peak) * 100;
    maxDd = Math.max(maxDd, dd);
    equityCurve[i] = { t, equity: round(e, 2), drawdownPct: round(dd, 3) };
  }
  const drawdownCurve: EquityPoint[] = equityCurve.map((p) => ({
    t: p.t,
    equity: p.equity,
    drawdownPct: p.drawdownPct,
  }));

  // --- Stats computed from the generated series (not hardcoded) ---
  // Sharpe/Sortino use the equity curve's own per-period returns, annualized by
  // the real sample spacing — so the same strategy over 30/75/365 days yields a
  // comparable ratio instead of a range-driven sweep.
  const periodReturns: number[] = [];
  for (let i = 1; i < equityCurve.length; i++) {
    const prev = equityCurve[i - 1].equity;
    if (prev > 0) periodReturns.push((equityCurve[i].equity - prev) / prev);
  }
  const nPeriods = periodReturns.length;
  const mean = nPeriods ? periodReturns.reduce((s, r) => s + r, 0) / nPeriods : 0;
  const variance = nPeriods
    ? periodReturns.reduce((s, r) => s + (r - mean) ** 2, 0) / nPeriods
    : 0;
  const std = Math.sqrt(variance);
  const downsideDev = nPeriods
    ? Math.sqrt(periodReturns.reduce((s, r) => s + Math.min(0, r) ** 2, 0) / nPeriods)
    : 0;
  const periodsPerYear = (pointCount / totalDays) * 252;
  const annualFactor = Math.sqrt(periodsPerYear);
  const wins = trades.filter((t) => t.pnl > 0);
  const losses = trades.filter((t) => t.pnl < 0);
  const grossWin = wins.reduce((s, t) => s + t.pnl, 0);
  const grossLoss = Math.abs(losses.reduce((s, t) => s + t.pnl, 0));
  const avgWin = wins.length ? grossWin / wins.length : 0;
  const avgLoss = losses.length ? grossLoss / losses.length : 0;
  const stats: BacktestStats = {
    sharpe: round(std > 0 ? (mean / std) * annualFactor : 0, 2),
    sortino: round(downsideDev > 0 ? (mean / downsideDev) * annualFactor : 0, 2),
    maxDrawdownPct: round(maxDd, 2),
    winRate: round(trades.length ? wins.length / trades.length : 0, 4),
    payoffRatio: round(avgLoss > 0 ? avgWin / avgLoss : avgWin > 0 ? 4 : 0, 2),
    totalTrades: trades.length,
    netPnl: round(trades.reduce((s, t) => s + t.pnl, 0), 2),
    profitFactor: round(grossLoss > 0 ? grossWin / grossLoss : grossWin > 0 ? 4 : 0, 2),
  };

  return {
    id: `bt-run-${(opts.seed % 100000).toString(36)}-${now.toString(36)}`,
    params,
    status: 'complete',
    progress: 1,
    startedAt: now - Math.round(rand(rng, 8, 15) * 1000),
    finishedAt: now,
    stats,
    equityCurve,
    drawdownCurve,
    trades,
  };
}