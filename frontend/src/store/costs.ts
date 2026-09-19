import { create } from 'zustand'
import type { CostFilter, CostSummary, LlmUsage } from '../api/contract'
import { realTradingApi } from '../api/real/rest'
import { ApiError } from '../api/real/client'

/** Group-by dimension for the cost summary breakdown. */
export type CostGroupBy = 'day' | 'agent' | 'model'

export const COST_GROUP_BYS: readonly CostGroupBy[] = ['day', 'agent', 'model'] as const

interface CostsState {
  costs: LlmUsage[]
  summary: CostSummary | null
  /** Server-side ledger filter (runId/agent/model/from/to/limit). */
  filter: CostFilter
  groupBy: CostGroupBy
  /** True after the first load settles — the lazy-load gate for AuditView. */
  loaded: boolean
  costsLoading: boolean
  summaryLoading: boolean
  /** Human message naming the surface, or null when the panel is healthy. */
  costsError: string | null
  summaryError: string | null
  /** Fetch ledger + summary with the current filter (or `filter` when given). */
  load: (filter?: CostFilter) => Promise<void>
  /**
   * Replace the server filter and refetch. The ledger always refetches; the
   * summary only refetches when its window (`from`/`to`) changed — the
   * summary endpoint aggregates over the time window, not run/agent/model.
   */
  setFilter: (next: CostFilter) => Promise<void>
  setGroupBy: (groupBy: CostGroupBy) => Promise<void>
  retryCosts: () => Promise<void>
  retrySummary: () => Promise<void>
}

/** Loading floor so the skeleton reads as a deliberate beat, not a flash. */
const FLOOR_MS = 450

const floor = () => new Promise((r) => setTimeout(r, FLOOR_MS))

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
 * Drop blank server-filter fields so the transport never sends e.g.
 * `runId=` (exact-match on empty string) or `agent=` unintentionally.
 */
function cleanFilter(filter: CostFilter): CostFilter {
  const out: CostFilter = {}
  if (filter.runId?.trim()) out.runId = filter.runId.trim()
  if (filter.agent?.trim()) out.agent = filter.agent.trim()
  if (filter.model?.trim()) out.model = filter.model.trim()
  if (filter.from != null) out.from = filter.from
  if (filter.to != null) out.to = filter.to
  if (filter.limit != null) out.limit = filter.limit
  return out
}

/** True when the summary window (`from`/`to`) differs between filters. */
function windowChanged(a: CostFilter, b: CostFilter): boolean {
  return a.from !== b.from || a.to !== b.to
}

/**
 * AI cost audit data over the real REST transport.
 *
 * `load()` fetches the per-call ledger (GET /api/ai-costs, threaded with the
 * current server filter — runId/agent/model/from/to/limit, server default
 * limit 200, newest-first, or oldest-first when run-scoped) plus the
 * aggregated summary (GET /api/ai-costs/summary over the filter's from/to
 * window, grouped by the current groupBy). Text search / cost-source filter
 * inside the costs tab stays client-side over the fetched server list.
 *
 * The two fetches run in parallel (one `Promise.all`), so the 450 ms
 * skeleton floor reads as a single beat, not a doubled delay — the same
 * floor value as the audit store for a consistent feel.
 */
export const useCostsStore = create<CostsState>((set, get) => {
  let costsGen = 0
  let summaryGen = 0
  let costsLoop: Promise<void> | null = null
  let summaryLoop: Promise<void> | null = null

  const fetchCostsOnce = async (gen: number): Promise<void> => {
    set({ costsLoading: true, costsError: null })
    const wait = floor()
    try {
      const costs = await realTradingApi.getAiCosts(cleanFilter(get().filter))
      await wait
      if (gen !== costsGen) return
      set({ costs, costsLoading: false })
    } catch (err) {
      await wait
      if (gen !== costsGen) return
      set({ costsLoading: false, costsError: describeStatus(statusOf(err), 'AI costs') })
    }
  }

  const ensureCosts = (): Promise<void> => {
    costsLoop ??= (async () => {
      for (;;) {
        const gen = costsGen
        await fetchCostsOnce(gen)
        if (gen === costsGen) break
      }
    })().finally(() => {
      costsLoop = null
    })
    return costsLoop
  }

  const fetchSummaryOnce = async (gen: number): Promise<void> => {
    const groupBy = get().groupBy
    const { from, to } = get().filter
    set({ summaryLoading: true, summaryError: null })
    const wait = floor()
    try {
      // The summary endpoint only aggregates over the time window — it takes
      // no runId/agent/model/limit, so those are deliberately not sent.
      const summary = await realTradingApi.getAiCostSummary({ from, to, groupBy })
      await wait
      if (gen !== summaryGen) return
      set({ summary, summaryLoading: false })
    } catch (err) {
      await wait
      if (gen !== summaryGen) return
      set({
        summaryLoading: false,
        summaryError: describeStatus(statusOf(err), 'AI cost summary'),
      })
    }
  }

  const ensureSummary = (): Promise<void> => {
    summaryLoop ??= (async () => {
      for (;;) {
        const gen = summaryGen
        await fetchSummaryOnce(gen)
        if (gen === summaryGen) break
      }
    })().finally(() => {
      summaryLoop = null
    })
    return summaryLoop
  }

  return {
    costs: [],
    summary: null,
    filter: {},
    groupBy: 'day',
    loaded: false,
    costsLoading: true,
    summaryLoading: true,
    costsError: null,
    summaryError: null,
    load: (filter) => {
      if (filter) {
        const clean = cleanFilter(filter)
        if (JSON.stringify(clean) !== JSON.stringify(get().filter)) {
          // Bump BEFORE the fetch loops read the filter, so in-flight
          // responses are discarded and refetched with the latest filter.
          costsGen += 1
          summaryGen += 1
          set({ filter: clean })
        }
      }
      // Parallel: one shared beat, not a doubled floor. `loaded` flips on
      // settle (even on failure) so the AuditView lazy-load gate fires once
      // and later failures are left to the per-panel retries.
      return Promise.all([ensureCosts(), ensureSummary()])
        .then(() => undefined)
        .finally(() => {
          set({ loaded: true })
        })
    },
    setFilter: (next) => {
      const clean = cleanFilter(next)
      const prev = get().filter
      if (JSON.stringify(clean) === JSON.stringify(prev)) {
        return Promise.resolve()
      }
      // Bump the generations BEFORE the fetch loops read the filter, so a
      // change made mid-flight discards the stale response and refetches.
      costsGen += 1
      const refetchSummary = windowChanged(clean, prev)
      if (refetchSummary) summaryGen += 1
      set({ filter: clean })
      return Promise.all([
        ensureCosts(),
        ...(refetchSummary ? [ensureSummary()] : []),
      ]).then(() => undefined)
    },
    setGroupBy: (groupBy) => {
      if (groupBy === get().groupBy) return Promise.resolve()
      // Bump the generation BEFORE the fetch loop reads groupBy, so a change
      // made mid-flight discards the stale response and refetches.
      summaryGen += 1
      set({ groupBy })
      return ensureSummary()
    },
    retryCosts: () => {
      costsGen += 1
      return ensureCosts()
    },
    retrySummary: () => {
      summaryGen += 1
      return ensureSummary()
    },
  }
})
