import { create } from 'zustand'
import type { BacktestParams, BacktestRun } from '../api/contract'
import { STAGE_MESSAGES, runMockBacktest } from '../api/mock/backtest'
import { mockApi } from '../api/mock/rest'

/** Re-exported so `RunProgress` reads the stage copy without touching the mock. */
export const stageMessages = STAGE_MESSAGES

type BacktestHandle = ReturnType<typeof runMockBacktest>

interface BacktestState {
  history: BacktestRun[]
  /** Runs finished in this session. The mock transport only registers a queued
   * row, so these carry the real outcome and override it when the lists merge. */
  sessionResults: BacktestRun[]
  /** Seeded history merged with this session's runs, newest first. */
  historyRows: BacktestRun[]
  historyLoading: boolean
  historyError: boolean
  loadHistory: () => Promise<void>

  running: boolean
  progress: number
  displayed: BacktestRun | null

  start: (params: BacktestParams) => void
  cancel: () => void
  select: (run: BacktestRun) => void
  teardown: () => void
}

/** Seeded history merged with session results, newest first. `queued` rows are
 * ephemeral registrations from `startBacktest` that the mock never advances —
 * their finalised twin supersedes them. */
function mergeRows(history: BacktestRun[], sessionResults: BacktestRun[]): BacktestRun[] {
  const byId = new Map<string, BacktestRun>()
  for (const run of history) {
    if (run.status !== 'queued') byId.set(run.id, run)
  }
  for (const run of sessionResults) byId.set(run.id, run)
  return [...byId.values()].sort((a, b) => b.startedAt - a.startedAt)
}

export const useBacktestStore = create<BacktestState>((set, get) => {
  let handle: BacktestHandle | null = null
  let runId: string | null = null
  // Invalidates callbacks/promises from superseded or torn-down runs.
  let token = 0
  // Invalidates an in-flight history fetch on teardown, like the old view's
  // `disposed` flag.
  let historyToken = 0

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
        const [runs] = await Promise.all([mockApi.getBacktestHistory(), floor])
        if (historyToken !== myToken) return
        set({
          history: runs,
          historyRows: mergeRows(runs, get().sessionResults),
          historyLoading: false,
        })
      } catch {
        if (historyToken !== myToken) return
        set({ historyError: true, historyLoading: false })
      }
    },

    running: false,
    progress: 0,
    displayed: null,

    start: (params) => {
      // Supersede any in-flight run. Its cancel callback fires synchronously
      // (and is still valid at this point), exactly as the old view logic did.
      handle?.cancel()
      handle = null
      runId = null
      const myToken = ++token
      set({ running: true, progress: 0 })

      handle = runMockBacktest(params, (update) => {
        if (token !== myToken) return
        if (update.status === 'running') {
          set({ progress: update.progress })
          return
        }
        handle = null
        // Adopt the registered id so the history row and the results agree.
        const finalised: BacktestRun = runId != null ? { ...update, id: runId } : update
        set((s) => {
          const sessionResults = [
            finalised,
            ...s.sessionResults.filter((r) => r.id !== finalised.id),
          ]
          return {
            running: false,
            progress: update.status === 'complete' ? 1 : update.progress,
            displayed: finalised,
            sessionResults,
            historyRows: mergeRows(s.history, sessionResults),
          }
        })
      })

      // Register the run in the mock's history, then adopt its id.
      void mockApi.startBacktest(params).then((queued) => {
        if (token !== myToken) return
        runId = queued.id
        set((s) => {
          const history = [queued, ...s.history.filter((r) => r.id !== queued.id)]
          return { history, historyRows: mergeRows(history, s.sessionResults) }
        })
      })
    },

    cancel: () => {
      // Let the handle's cancel callback land first (it flips `displayed` to
      // the cancelled run), then drop the handle.
      handle?.cancel()
      handle = null
    },

    select: (run) => set({ displayed: run }),

    teardown: () => {
      // Invalidate first so the cancel callback's state update is suppressed
      // (the view has unmounted), then stop the run's timers.
      token++
      historyToken++
      const local = handle
      handle = null
      runId = null
      local?.cancel()
      set({
        running: false,
        progress: 0,
        displayed: null,
        sessionResults: [],
        history: [],
        historyRows: [],
        historyLoading: true,
        historyError: false,
      })
    },
  }
})
