/**
 * Audit view helpers — pure formatting + derived analytics.
 *
 * All numbers shown in the detail drill-down are derived from the trade's
 * own fields so the story is internally consistent (SL distance from
 * entry/sl, risk USD from lots × 100 × distance, etc.).
 */
import type { AgentRun, Bias, Trade, TradingSession } from '@/api/contract'

export const SESSION_LABELS: Record<TradingSession, string> = {
  asian: 'Asian',
  london: 'London',
  newyork: 'New York',
  rollover: 'Rollover',
  unknown: 'Unknown',
}

export const OUTCOME_LABELS: Record<Trade['outcome'], string> = {
  win: 'Win',
  loss: 'Loss',
  breakeven: 'Breakeven',
}

export const RUN_OUTCOME_LABELS: Record<AgentRun['outcome'], string> = {
  trade: 'Trade placed',
  pass: 'Passed',
  veto: 'Vetoed',
}

const pad2 = (n: number): string => String(n).padStart(2, '0')

const round2 = (v: number): number => Math.round(v * 100) / 100

/** `2026-09-12 14:32` (UTC — sessions are GMT-based). */
export function fmtDateTime(ms: number): string {
  const d = new Date(ms)
  return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())} ${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}`
}

/** `2026-09-12` (UTC). */
export function fmtDate(ms: number): string {
  const d = new Date(ms)
  return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}`
}

export function fmtPrice(v: number): string {
  return v.toFixed(2)
}

/** Signed USD with typographic minus, matching the top-bar convention. */
export function fmtUsd(v: number): string {
  const sign = v > 0 ? '+' : v < 0 ? '\u2212' : ''
  return `${sign}$${Math.abs(v).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`
}

/** Plain signed USD (`-$1.23` for negatives, `$1.23` otherwise). */
export function fmtUsdPlain(v: number): string {
  const sign = v < 0 ? '-' : ''
  return `${sign}$${Math.abs(v).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`
}

export function fmtR(r: number): string {
  const sign = r > 0 ? '+' : r < 0 ? '\u2212' : ''
  return `${sign}${Math.abs(r).toFixed(2)}R`
}

export function fmtMs(ms: number): string {
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(2)} s`
}

/** `2h 14m` style holding period. */
export function fmtDuration(fromMs: number, toMs: number): string {
  const mins = Math.max(1, Math.round((toMs - fromMs) / 60_000))
  const h = Math.floor(mins / 60)
  const m = mins % 60
  return h > 0 ? `${h}h ${pad2(m)}m` : `${m}m`
}

export function biasLabel(bias: Bias): string {
  return bias.charAt(0).toUpperCase() + bias.slice(1)
}

/**
 * Strategy badge label from the owning method tag: `06:30 ST` for the
 * session-transition slot, `Core` for the pipeline (any other tag), `—`
 * when the method is unknown (adopted / legacy / older payloads).
 */
export function strategyLabel(method?: string | null): string {
  if (!method) return '—'
  return method === 'session_transition' ? '06:30 ST' : 'Core'
}

/** Sum of per-agent step latencies for a run. */
export function runLatencyMs(run: AgentRun): number {
  return run.steps.reduce((s, step) => s + step.latencyMs, 0)
}

/** Unique model identifiers used across a run's steps. */
export function runModels(run: AgentRun): string[] {
  return Array.from(new Set(run.steps.map((s) => s.model)))
}

// ---------------------------------------------------------------------------
// Equity at entry — modelled as base + pnl of every trade that CLOSED before
// this one OPENED (chronologically earlier realizations).
// ---------------------------------------------------------------------------

const BASE_EQUITY = 25_000

export function makeEquityAtEntry(trades: Trade[]): (trade: Trade) => number {
  const chrono = [...trades].sort((a, b) => a.closedAt - b.closedAt)
  const closedAt: number[] = []
  const cumEquity: number[] = []
  let eq = BASE_EQUITY
  for (const t of chrono) {
    eq = round2(eq + t.pnl)
    closedAt.push(t.closedAt)
    cumEquity.push(eq)
  }
  return (trade) => {
    // First index with closedAt >= trade.openedAt (upper bound search).
    let lo = 0
    let hi = closedAt.length
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (closedAt[mid] < trade.openedAt) lo = mid + 1
      else hi = mid
    }
    return lo === 0 ? BASE_EQUITY : cumEquity[lo - 1]
  }
}

// ---------------------------------------------------------------------------
// Risk calculation inputs — derived from the trade itself.
// ---------------------------------------------------------------------------

export interface TradeRisk {
  equityAtEntry: number
  atr: number
  slDistance: number
  tpDistance: number
  rr: number
  riskBudgetUsd: number
  rawLots: number
  kellyLots: number
  appliedLots: number
  executedLots: number
  riskUsd: number
  riskPct: number
}

export function computeTradeRisk(trade: Trade, equityAtEntry: number): TradeRisk {
  const slDistance = Math.abs(trade.entry - trade.sl)
  const tpDistance = Math.abs(trade.tp - trade.entry)
  const atr = slDistance / 1.25 // SL convention: 1.25 × ATR(14)
  const riskBudgetUsd = equityAtEntry * 0.01 // 1% per trade
  const usdPerLot = 100 * slDistance // 100 oz per standard lot
  const rawLots = usdPerLot > 0 ? riskBudgetUsd / usdPerLot : 0
  // Full Kelly f* = W − (1−W)/b on live stats (W 62%, payoff 1.4); quartered.
  const kellyFull = 0.62 - 0.38 / 1.4
  const kellyLots = usdPerLot > 0 ? (kellyFull * 0.25 * equityAtEntry) / usdPerLot : 0
  const appliedLots = Math.min(rawLots, kellyLots)
  const riskUsd = trade.lots * usdPerLot
  const riskPct = equityAtEntry > 0 ? (riskUsd / equityAtEntry) * 100 : 0
  return {
    equityAtEntry,
    atr,
    slDistance,
    tpDistance,
    rr: slDistance > 0 ? tpDistance / slDistance : 0,
    riskBudgetUsd,
    rawLots,
    kellyLots,
    appliedLots,
    executedLots: trade.lots,
    riskUsd,
    riskPct,
  }
}

// ---------------------------------------------------------------------------
// TimesFM forecast fan — plausible quantile band derived from the trade's
// own entry / exit / SL / TP. History line into entry, dashed point forecast
// toward exit, shaded interval widening with horizon.
// ---------------------------------------------------------------------------

export interface ForecastPoint {
  label: string
  /** Point path (history solid until entry, forecast dashed after). */
  price: number
  /** Lower edge of the quantile band (stack base). */
  lo: number
  /** Band height (stacked on `lo` → upper edge = lo + band). */
  band: number
  /** Solid history line value (null after entry). */
  history: number | null
  /** Dashed forecast line value (null before entry). */
  forecast: number | null
}

function hashId(id: string): number {
  let h = 2166136261
  for (let i = 0; i < id.length; i++) h = Math.imul(h ^ id.charCodeAt(i), 16777619)
  return h >>> 0
}

export function buildForecastSeries(trade: Trade): ForecastPoint[] {
  const dir = trade.direction === 'long' ? 1 : -1
  const { entry, exit, sl, tp } = trade
  const slDist = Math.abs(entry - sl)
  const tpDist = Math.abs(tp - entry)
  const h = hashId(trade.id)

  // History: 4 wobbly bars drifting into the entry, then the entry itself.
  const histLabels = ['-4h', '-3h', '-2h', '-1h', 'entry'] as const
  const hist: number[] = []
  for (let i = 0; i < 4; i++) {
    const wob = (((h >>> (i * 4)) & 15) / 15 - 0.5) * slDist * 0.8
    const approach = -dir * slDist * 0.14 * (4 - i)
    hist.push(round2(entry + approach + wob))
  }
  hist.push(entry)

  const points: ForecastPoint[] = histLabels.map((label, i) => ({
    label,
    price: hist[i],
    lo: hist[i],
    band: 0,
    history: hist[i],
    forecast: i === 4 ? entry : null,
  }))

  // Forecast: point path entry → exit; band skews toward TP, capped by SL side.
  const fwdLabels = ['+1h', '+2h', 'exit'] as const
  fwdLabels.forEach((label, i) => {
    const prog = (i + 1) / fwdLabels.length
    const price = round2(entry + (exit - entry) * prog)
    const tpSide = dir * prog * tpDist * 0.4
    const slSide = -dir * prog * slDist * 0.7
    const hi = Math.max(price + tpSide, price + slSide)
    const lo = Math.min(price + tpSide, price + slSide)
    points.push({
      label,
      price,
      lo: round2(lo),
      band: round2(hi - lo),
      history: null,
      forecast: price,
    })
  })

  return points
}