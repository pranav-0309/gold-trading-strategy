import { create } from 'zustand'
import type { AgentRun, Trade } from '../api/contract'
import { mockApi } from '../api/mock/rest'

interface AuditState {
  trades: Trade[]
  runs: AgentRun[]
  loading: boolean
  error: boolean
  load: () => Promise<void>
}

/**
 * Audit data cache — fetched once and shared across mounts and filter changes
 * (the previous module-level cache, now a store so views never touch the mock).
 */
export const useAuditStore = create<AuditState>((set) => {
  let loaded = false
  let inflight: Promise<void> | null = null

  return {
    trades: [],
    runs: [],
    loading: true,
    error: false,

    load: () => {
      if (loaded) return Promise.resolve()
      inflight ??= (async () => {
        set({ loading: true, error: false })
        // Floor on the loading state so the skeleton reads as a deliberate
        // beat rather than a single-frame flash (mirrors the old view logic).
        const floor = new Promise((r) => setTimeout(r, 450))
        try {
          const [trades, runs] = await Promise.all([
            mockApi.getTrades(),
            mockApi.getAgentRuns(),
          ])
          await floor
          loaded = true
          set({ trades, runs, loading: false })
        } catch {
          // Clear the in-flight guard so a retry can issue a fresh request.
          set({ error: true, loading: false })
        } finally {
          inflight = null
        }
      })()
      return inflight
    },
  }
})
