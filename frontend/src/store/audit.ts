import { create } from 'zustand'
import type {
  AgentRun,
  AgentRunFilter,
  AgentRunTotals,
  Trade,
  TradeFilter,
} from '../api/contract'
import { realTradingApi } from '../api/real/rest'
import { ApiError } from '../api/real/client'

/**
 * Full run detail as served by GET /api/agent-runs/{id}: the contract
 * `AgentRun` plus the audit extras (full setup bundle, forecast ref,
 * provenance flags, cost totals). Passed through, never reshaped.
 */
export interface AgentRunDetail extends AgentRun {
  reason?: string | null
  forecastRef?: string | null
  provenance?: {
    forecast_ref?: string | null
    forecast_degraded?: boolean
    forecast_error?: string | null
    calendar_stale?: boolean
    calendar_reason?: string | null
    news_degraded?: boolean
    news_reason?: string | null
  } | null
  totals?: AgentRunTotals & Record<string, number | string | boolean | null | undefined>
  setupFull?: {
    description?: string
    timeframe?: string
    bias?: string
    direction?: string
    triggerPrice?: number
    atr?: number
    triggerTimeMs?: number
    reasonCodes?: string[]
  } | null
}

interface AuditState {
  trades: Trade[]
  runs: AgentRun[]
  /** Initial-load aggregate (kept so existing mounts don't break). */
  loading: boolean
  /** Any-panel failure (kept so existing mounts don't break). */
  error: boolean
  load: (tradeFilter?: TradeFilter, runFilter?: AgentRunFilter) => Promise<void>

  // -- Phase 6: server-side filtering + per-panel status ----------------------
  tradeFilter: TradeFilter
  runFilter: AgentRunFilter
  setTradeFilter: (next: TradeFilter) => Promise<void>
  setRunFilter: (next: AgentRunFilter) => Promise<void>
  tradesLoading: boolean
  runsLoading: boolean
  /** Human message naming the surface, or null when the panel is healthy. */
  tradesError: string | null
  runsError: string | null
  retryTrades: () => Promise<void>
  retryRuns: () => Promise<void>

  // -- Phase 6: drill-down detail ---------------------------------------------
  runDetails: Record<string, AgentRunDetail>
  detailLoadingId: string | null
  /** Human message for the last detail failure, or null. */
  detailError: string | null
  detailFailedId: string | null
  loadRunDetail: (id: string, opts?: { reload?: boolean }) => Promise<AgentRunDetail | null>
}

/** Loading floor so the skeleton reads as a deliberate beat, not a flash. */
const FLOOR_MS = 450

const floor = () => new Promise((r) => setTimeout(r, FLOOR_MS))

/**
 * The server rejects `session=unknown` with 422 (stored adopted legs carry
 * session "unknown", but it is display-only — never a filter value). Strip
 * it defensively so no caller can send it, even if the UI already excludes
 * the option.
 */
function sanitizeTradeFilter(filter: TradeFilter): TradeFilter {
  const { session, ...rest } = filter
  return session === 'unknown' ? { ...rest } : filter
}

/** User-facing message that names the surface. Branch on HTTP status. */
function describeStatus(status: number, surface: string): string {
  if (status === 0) return `Network unreachable — check the connection, then retry loading ${surface}`
  if (status === 401) return `Session expired — sign in again to load ${surface}`
  if (status === 404) return `${surface} not found`
  if (status === 422) return `Invalid filter for ${surface} — reset the filters and try again`
  if (status === 503) return `${surface} store unavailable — try again shortly`
  return `Couldn't load ${surface} — try again`
}

function statusOf(err: unknown): number {
  return err instanceof ApiError ? err.status : 0
}

/**
 * Audit data over the real REST transport.
 *
 * `load()` fetches real closed trades (GET /api/trades: newest-first by
 * closedAt, open legs excluded, server default limit 50 — no paging in
 * Phase 6, so no `limit` is sent) plus real agent runs (limit default 50).
 * Filters pass through as server query params; nothing is filtered in
 * memory here. Tab-level text search/sort inside the audit tabs stays
 * client-side over the fetched server list.
 */
export const useAuditStore = create<AuditState>((set, get) => {
  let initialLoaded = false
  let initialInflight: Promise<void> | null = null
  // Generation guard: a filter change made mid-flight bumps the generation.
  // The stale response is discarded and the loop refetches with the latest
  // filter, so the last filter set always wins (a bare `??=` guard would let
  // the first response win and drop the change).
  let tradesGen = 0
  let runsGen = 0
  let tradesLoop: Promise<void> | null = null
  let runsLoop: Promise<void> | null = null
  const detailInflight = new Map<string, Promise<AgentRunDetail | null>>()

  const fetchTradesOnce = async (gen: number): Promise<void> => {
    set({ tradesLoading: true, tradesError: null })
    const wait = floor()
    try {
      const trades = await realTradingApi.getTrades(
        sanitizeTradeFilter(get().tradeFilter),
      )
      await wait
      if (gen !== tradesGen) return
      set((s) => ({
        trades,
        tradesLoading: false,
        error: s.runsError != null,
      }))
    } catch (err) {
      await wait
      if (gen !== tradesGen) return
      const message = describeStatus(statusOf(err), 'trades')
      set({ tradesLoading: false, tradesError: message, error: true })
    }
  }

  const ensureTrades = (): Promise<void> => {
    tradesLoop ??= (async () => {
      for (;;) {
        const gen = tradesGen
        await fetchTradesOnce(gen)
        if (gen === tradesGen) break
      }
    })().finally(() => {
      tradesLoop = null
    })
    return tradesLoop
  }

  const fetchRunsOnce = async (gen: number): Promise<void> => {
    set({ runsLoading: true, runsError: null })
    const wait = floor()
    try {
      const runs = await realTradingApi.getAgentRuns(get().runFilter)
      await wait
      if (gen !== runsGen) return
      set((s) => ({ runs, runsLoading: false, error: s.tradesError != null }))
    } catch (err) {
      await wait
      if (gen !== runsGen) return
      set({ runsLoading: false, runsError: describeStatus(statusOf(err), 'agent runs'), error: true })
    }
  }

  const ensureRuns = (): Promise<void> => {
    runsLoop ??= (async () => {
      for (;;) {
        const gen = runsGen
        await fetchRunsOnce(gen)
        if (gen === runsGen) break
      }
    })().finally(() => {
      runsLoop = null
    })
    return runsLoop
  }

  return {
    trades: [],
    runs: [],
    loading: true,
    error: false,

    load: (tradeFilter, runFilter) => {
      if (tradeFilter) set({ tradeFilter: sanitizeTradeFilter(tradeFilter) })
      if (runFilter) set({ runFilter })
      if (initialLoaded) return Promise.resolve()
      initialInflight ??= (async () => {
        set({ loading: true, error: false })
        await Promise.all([ensureTrades(), ensureRuns()])
        initialLoaded = true
        set({ loading: get().tradesLoading || get().runsLoading })
      })().finally(() => {
        initialInflight = null
      })
      return initialInflight
    },

    tradeFilter: {},
    runFilter: {},
    setTradeFilter: (next) => {
      const clean = sanitizeTradeFilter(next)
      if (JSON.stringify(clean) === JSON.stringify(get().tradeFilter)) {
        return Promise.resolve()
      }
      // Bump the generation BEFORE the fetch loop reads the filter, so a
      // change made mid-flight discards the stale response and refetches.
      tradesGen += 1
      set({ tradeFilter: clean })
      return ensureTrades()
    },
    setRunFilter: (next) => {
      if (JSON.stringify(next) === JSON.stringify(get().runFilter)) {
        return Promise.resolve()
      }
      runsGen += 1
      set({ runFilter: next })
      return ensureRuns()
    },
    tradesLoading: true,
    runsLoading: true,
    tradesError: null,
    runsError: null,
    retryTrades: () => ensureTrades(),
    retryRuns: () => ensureRuns(),

    runDetails: {},
    detailLoadingId: null,
    detailError: null,
    detailFailedId: null,
    loadRunDetail: (id, opts) => {
      const cached = get().runDetails[id]
      if (cached && !opts?.reload) return Promise.resolve(cached)
      const running = detailInflight.get(id)
      if (running) return running
      // Call getAgentRun on realTradingApi directly: it is OPTIONAL on the
      // TradingApi type, so no optional-chain through the interface.
      const task = (async (): Promise<AgentRunDetail | null> => {
        set({ detailLoadingId: id, detailError: null, detailFailedId: null })
        try {
          const detail = (await realTradingApi.getAgentRun(id)) as AgentRunDetail
          set((s) => ({
            runDetails: { ...s.runDetails, [id]: detail },
            detailLoadingId: null,
          }))
          return detail
        } catch (err) {
          set({
            detailLoadingId: null,
            detailError: describeStatus(statusOf(err), 'the full run detail'),
            detailFailedId: id,
          })
          return get().runDetails[id] ?? null
        } finally {
          detailInflight.delete(id)
        }
      })()
      detailInflight.set(id, task)
      return task
    },
  }
})
