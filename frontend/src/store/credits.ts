import { create } from 'zustand'
import type { AiCredits } from '@/api/contract'
import { realTradingApi } from '@/api/real/rest'
import { ApiError } from '@/api/real/client'

/** TopBar poll cadence — the balance is a slow-moving account-level number. */
export const CREDITS_POLL_MS = 30_000

interface CreditsState {
  credits: AiCredits | null
  /** True until the first refresh settles (success or failure). */
  loading: boolean
  /** Human message naming the surface, or null when healthy. */
  error: string | null
  refresh: () => Promise<void>
}

/** Loading floor so the readout reads as a deliberate beat, not a flash. */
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
 * AI Gateway credit balance over the real REST transport.
 *
 * `refresh()` fetches the current balance (GET /api/ai-credits). Polling lives
 * in TopBar — this store only holds the snapshot plus the single-flight
 * refresh action, so CostsTab can read the same value without its own fetch.
 * A failed poll keeps the last known balance: it is not a state change.
 */
export const useCreditsStore = create<CreditsState>((set, get) => {
  let gen = 0
  let loop: Promise<void> | null = null

  const fetchOnce = async (myGen: number): Promise<void> => {
    // Only the first load may flash the loading state — a background poll
    // over an existing value must not collapse the readout.
    if (get().credits == null) set({ loading: true, error: null })
    const wait = floor()
    try {
      const credits = await realTradingApi.getAiCredits()
      await wait
      if (myGen !== gen) return
      set({ credits, loading: false, error: null })
    } catch (err) {
      await wait
      if (myGen !== gen) return
      set({ loading: false, error: describeStatus(statusOf(err), 'AI credits') })
    }
  }

  const ensureCredits = (): Promise<void> => {
    loop ??= (async () => {
      for (;;) {
        const myGen = gen
        await fetchOnce(myGen)
        if (myGen === gen) break
      }
    })().finally(() => {
      loop = null
    })
    return loop
  }

  return {
    credits: null,
    loading: true,
    error: null,
    refresh: () => {
      gen += 1
      return ensureCredits()
    },
  }
})
