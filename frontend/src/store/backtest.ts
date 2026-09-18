import { create } from 'zustand'
import type { BacktestParams, BacktestRun } from '../api/contract'
import { isApiError } from '../api/real/client'
import { realTradingApi } from '../api/real/rest'

/** Poll cadence for GET /api/backtests/{id} while a run is queued/running. */
export const POLL_INTERVAL_MS = 2000

function isActiveRun(run: BacktestRun): boolean {
  return run.status === 'queued' || run.status === 'running'
}

function isTerminalRun(run: BacktestRun): boolean {
  return run.status === 'complete' || run.status === 'cancelled' || run.status === 'failed'
}

/**
 * Server history merged with this session's full runs, newest first.
 * Queued/running summaries are legitimate server state, so they are kept
 * (an earlier merge dropped queued rows as ephemeral registrations). On
 * an id clash the session copy wins: list summaries omit
 * equityCurve/drawdownCurve/trades, so a summary must never supersede a
 * full run — and a summary is never rendered as complete.
 */
function mergeRows(history: BacktestRun[], sessionResults: BacktestRun[]): BacktestRun[] {
  const byId = new Map<string, BacktestRun>()
  for (const run of history) byId.set(run.id, run)
  for (const run of sessionResults) byId.set(run.id, run)
  return [...byId.values()].sort((a, b) => b.startedAt - a.startedAt)
}

interface BacktestState {
  history: BacktestRun[]
  /** Full runs fetched this session (POST/poll/single-GET). These carry the
   * real outcome and override summaries when the lists merge. */
  sessionResults: BacktestRun[]
  /** Server history merged with this session's runs, newest first. */
  historyRows: BacktestRun[]
  historyLoading: boolean
  historyError: boolean
  loadHistory: () => Promise<void>

  running: boolean
  progress: number
  /** Id of the run currently being polled, if any. */
  activeRunId: string | null
  displayed: BacktestRun | null
  detailLoading: boolean
  detailError: boolean
  /** Last startBacktest failure (422 empty-history window, 409-busy fallback,
   * network/5xx) — rendered as an inline form error. */
  startError: string | null
  /** In-progress run id blocking a 409 start — the view links to it. */
  conflictRunId: string | null

  start: (params: BacktestParams) => Promise<void>
  cancel: () => Promise<void>
  select: (run: BacktestRun) => Promise<void>
  retryDisplayed: () => Promise<void>
  clearStartError: () => void
  clearConflict: () => void
  teardown: () => void
}

export const useBacktestStore = create<BacktestState>((set, get) => {
  // Invalidates poll callbacks from superseded or torn-down runs.
  let token = 0
  // Guards in-flight history fetches: loadHistory captures the current
  // historyToken and drops its result once teardown has advanced it.
  let historyToken = 0
  let pollTimer: ReturnType<typeof setInterval> | null = null
  let ticking = false
  let lastSelected: BacktestRun | null = null

  function stopPolling(): void {
    if (pollTimer != null) {
      clearInterval(pollTimer)
      pollTimer = null
    }
    ticking = false
  }

  /** Upsert a full run into the session cache and re-merge the rows. */
  function putFull(run: BacktestRun): void {
    set((s) => {
      const sessionResults = [run, ...s.sessionResults.filter((r) => r.id !== run.id)]
      return { sessionResults, historyRows: mergeRows(s.history, sessionResults) }
    })
  }

  async function pollTick(id: string, myToken: number): Promise<void> {
    let run: BacktestRun
    try {
      run = await realTradingApi.getBacktestRun(id)
    } catch {
      // Transient poll failure — keep polling; the next tick retries.
      return
    }
    if (token !== myToken || get().activeRunId !== id) return
    putFull(run)
    if (isTerminalRun(run)) {
      stopPolling()
      set((s) => ({
        running: false,
        activeRunId: null,
        progress: run.status === 'complete' ? 1 : run.progress,
        // Follow the active run to its outcome, but never clobber a run the
        // user explicitly selected while the poll was in flight.
        displayed: s.displayed?.id === id ? run : s.displayed,
      }))
    } else {
      set((s) => ({
        progress: run.progress,
        displayed: s.displayed?.id === id ? run : s.displayed,
      }))
    }
  }

  function beginPolling(id: string, myToken: number): void {
    stopPolling()
    pollTimer = setInterval(() => {
      if (ticking) return
      ticking = true
      void pollTick(id, myToken).finally(() => {
        ticking = false
      })
    }, POLL_INTERVAL_MS)
  }

  /** Hydrate queued/running summaries via single-run GET and resume polling
   * the newest active run when nothing is being polled. */
  async function hydrateActive(summaries: BacktestRun[], myHistoryToken: number): Promise<void> {
    const actives = summaries.filter(isActiveRun)
    if (actives.length === 0) return
    const fulls = await Promise.all(
      actives.map((r) => realTradingApi.getBacktestRun(r.id).catch(() => null)),
    )
    if (historyToken !== myHistoryToken) return
    for (const full of fulls) {
      if (full != null) putFull(full)
    }
    const s = get()
    if (s.activeRunId != null || s.running) return
    const newest = [...actives].sort((a, b) => b.startedAt - a.startedAt)[0]
    const fresh = get().sessionResults.find((r) => r.id === newest.id)
    if (fresh != null && !isTerminalRun(fresh)) {
      set({ running: true, activeRunId: fresh.id, progress: fresh.progress })
      beginPolling(fresh.id, token)
    }
  }

  return {
    history: [],
    sessionResults: [],
    historyRows: [],
    historyLoading: true,
    historyError: false,

    loadHistory: async () => {
      const myToken = historyToken
      set({ historyLoading: true, historyError: false })
      try {
        // Floor on the initial load so the skeleton reads as a deliberate beat
        // rather than a single-frame flash (mirrors the old view logic).
        const floor = new Promise((r) => setTimeout(r, 300))
        const [runs] = await Promise.all([realTradingApi.getBacktestHistory(), floor])
        if (historyToken !== myToken) return
        set({
          history: runs,
          historyRows: mergeRows(runs, get().sessionResults),
          historyLoading: false,
        })
        await hydrateActive(runs, myToken)
      } catch {
        if (historyToken !== myToken) return
        set({ historyError: true, historyLoading: false })
      }
    },

    running: false,
    progress: 0,
    activeRunId: null,
    displayed: null,
    detailLoading: false,
    detailError: false,
    startError: null,
    conflictRunId: null,

    start: async (params) => {
      // Supersede any in-flight poll, exactly as the previous generation
      // logic did for its local timers. No client-side queue: the server runs
      // one backtest at a time and answers 409 while one is active.
      stopPolling()
      const myToken = ++token
      lastSelected = null
      set({
        running: true,
        progress: 0,
        activeRunId: null,
        startError: null,
        conflictRunId: null,
        detailError: false,
      })

      let started: BacktestRun
      try {
        started = await realTradingApi.startBacktest(params)
      } catch (err) {
        if (token !== myToken) return
        // Branch on HTTP status, not the envelope code (the wire code for a
        // busy runner is the generic "conflict").
        if (isApiError(err) && err.status === 409) {
          set({ running: false })
          try {
            const runs = await realTradingApi.getBacktestHistory()
            if (token !== myToken) return
            const active = runs.find(isActiveRun) ?? null
            set((s) => ({
              history: runs,
              historyRows: mergeRows(runs, s.sessionResults),
              conflictRunId: active?.id ?? null,
              startError:
                active == null ? 'A backtest run is already in progress.' : null,
            }))
            await hydrateActive(runs, historyToken)
          } catch {
            if (token !== myToken) return
            set({
              conflictRunId: null,
              startError: 'A backtest run is already in progress.',
            })
          }
          return
        }
        // 422 (empty-history window, bad range, unsupported TF combo) and any
        // other failure surface inline — the 422 message names the date range.
        set({ running: false, startError: err instanceof Error ? err.message : 'Could not start the backtest.' })
        return
      }
      if (token !== myToken) return
      putFull(started)
      if (isTerminalRun(started)) {
        set({
          running: false,
          activeRunId: null,
          progress: started.status === 'complete' ? 1 : started.progress,
          displayed: started,
        })
        return
      }
      set({
        running: true,
        activeRunId: started.id,
        progress: started.progress,
        displayed: started,
      })
      beginPolling(started.id, myToken)
    },

    cancel: async () => {
      const id = get().activeRunId
      if (id == null) return
      const myToken = token
      let run: BacktestRun
      try {
        run = await realTradingApi.cancelBacktest(id)
      } catch (err) {
        // 409: the run already reached a terminal state — resolve locally by
        // fetching it.
        if (isApiError(err) && err.status === 409) {
          try {
            run = await realTradingApi.getBacktestRun(id)
          } catch {
            return
          }
        } else {
          // Sync once; if the fetch fails the poll loop keeps the UI live.
          try {
            const latest = await realTradingApi.getBacktestRun(id)
            if (token !== myToken || get().activeRunId !== id) return
            putFull(latest)
            set({ progress: latest.progress })
          } catch {
            // Poll loop retries on its next tick.
          }
          return
        }
      }
      if (token !== myToken || get().activeRunId !== id) return
      stopPolling()
      putFull(run)
      set({ running: false, activeRunId: null, progress: run.progress, displayed: run })
    },

    select: async (run) => {
      lastSelected = run
      const myToken = token
      set({ detailLoading: true, detailError: false })
      let full: BacktestRun
      try {
        // Summaries omit equityCurve/drawdownCurve/trades — always fetch the
        // full run before displaying charts/trades.
        full = await realTradingApi.getBacktestRun(run.id)
      } catch {
        if (token !== myToken) return
        set({ detailLoading: false, detailError: true })
        return
      }
      if (token !== myToken) return
      putFull(full)
      if (isActiveRun(full)) {
        // At most one run is active server-side — follow it with the poll.
        set({
          displayed: full,
          detailLoading: false,
          running: true,
          activeRunId: full.id,
          progress: full.progress,
        })
        beginPolling(full.id, myToken)
      } else {
        // Leave any in-flight poll alone — its terminal update won't clobber
        // this explicit selection (see pollTick).
        set({ displayed: full, detailLoading: false })
      }
    },

    retryDisplayed: () => {
      const target = lastSelected ?? get().displayed
      if (target == null) return Promise.resolve()
      return get().select(target)
    },

    clearStartError: () => set({ startError: null }),

    clearConflict: () => set({ conflictRunId: null }),

    teardown: () => {
      // Invalidate first so poll callbacks and history hydrations land
      // nowhere (the view has unmounted), then stop the poll timer.
      token++
      historyToken++
      stopPolling()
      lastSelected = null
      set({
        running: false,
        progress: 0,
        activeRunId: null,
        displayed: null,
        detailLoading: false,
        detailError: false,
        startError: null,
        conflictRunId: null,
        sessionResults: [],
        history: [],
        historyRows: [],
        historyLoading: true,
        historyError: false,
      })
    },
  }
})
