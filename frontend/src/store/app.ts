import { create } from 'zustand'
import type { ConfigVersion, RiskConfig } from '../api/contract'
import { isApiError, onUnauthorized as onRestUnauthorized } from '@/api/real/client'
import {
  clearAuth,
  isAuthenticated as hasStoredToken,
  login as realLogin,
} from '@/api/real/auth'
import { realTradingApi } from '@/api/real/rest'
import {
  disconnect,
  onUnauthorized as onSocketUnauthorized,
  subscribe,
} from '@/api/real/socket'

export type Theme = 'dark' | 'light'
export type SystemState = 'running' | 'paused'
export type ViewId = 'live' | 'backtest' | 'audit' | 'settings'

interface AppState {
  theme: Theme
  setTheme: (t: Theme) => void
  isAuthenticated: boolean
  /** True when the last logout came from a 401/4401 — the login form notices. */
  sessionExpired: boolean
  loginError: string | null
  login: (username: string, password: string) => Promise<boolean>
  logout: () => void
  systemState: SystemState
  setSystemState: (s: SystemState) => void
  /** Failed close tickets from a partial kill-switch flatten (503), if any. */
  killWarning: string[] | null
  activeView: ViewId
  setActiveView: (v: ViewId) => void
  riskConfig: RiskConfig | null
  configVersions: ConfigVersion[]
  settingsLoading: boolean
  settingsError: boolean
  loadSettings: () => Promise<void>
  saveRiskConfig: (cfg: RiskConfig, reason: string) => Promise<ConfigVersion | null>
  triggerKillSwitch: () => Promise<void>
  resumeTrading: () => Promise<void>
}

function initialTheme(): Theme {
  if (typeof document === 'undefined') return 'dark'
  return document.documentElement.classList.contains('dark') ? 'dark' : 'light'
}

/** Legacy pre-token session flag — removed on sight, the bearer token owns auth now. */
const LEGACY_SESSION_KEY = 'xau-session'

function clearLegacySession(): void {
  try {
    localStorage.removeItem(LEGACY_SESSION_KEY)
  } catch {
    // localStorage unavailable — nothing to clean up.
  }
}

/**
 * Pull the failed-ticket list out of a 503 error detail. The backend reports
 * `detail` as a string array (`"ticket=…: …"`); anything else is stringified
 * defensively so the warning never renders blank.
 */
function failedTickets(detail: unknown): string[] {
  if (Array.isArray(detail)) return detail.map((t) => String(t))
  if (detail !== null && typeof detail === 'object') {
    const rec = detail as Record<string, unknown>
    for (const key of ['failedTickets', 'failed_tickets', 'failures', 'tickets']) {
      if (Array.isArray(rec[key])) return (rec[key] as unknown[]).map((t) => String(t))
    }
  }
  return detail == null ? [] : [String(detail)]
}

export const useAppStore = create<AppState>((set, get) => {
  let settingsLoaded = false

  return {
    theme: initialTheme(),
    setTheme: (t) => {
      document.documentElement.classList.toggle('dark', t === 'dark')
      try {
        localStorage.setItem('xau-theme', t)
      } catch {
        // localStorage unavailable — theme applies for this session only
      }
      set({ theme: t })
    },
    // auth — real bearer token via api/real/auth.ts
    isAuthenticated: hasStoredToken(),
    sessionExpired: false,
    loginError: null,
    login: async (username, password) => {
      set({ loginError: null, sessionExpired: false })
      try {
        await realLogin({ username, password })
      } catch (err) {
        // Branch on HTTP status, never on the envelope code. A 401 from the
        // login call itself means bad credentials — not an expired session
        // (the client fires onUnauthorized for auth-required requests; login
        // passes auth:false, so it never fires there).
        if (isApiError(err) && err.status === 401) {
          set({ loginError: 'Invalid username or password' })
        } else {
          set({
            loginError: err instanceof Error ? err.message : 'Login failed — try again',
          })
        }
        return false
      }
      clearLegacySession()
      set({ isAuthenticated: true })
      return true
    },
    logout: () => {
      clearAuth()
      clearLegacySession()
      disconnect()
      set({ isAuthenticated: false, sessionExpired: false, loginError: null })
    },
    // kill switch mirrors here too so the dock/topbar react globally;
    // the market store mirrors systemState via socket system_state events —
    // keep both in sync through the subscription below.
    systemState: 'running',
    setSystemState: (s) => set({ systemState: s }),
    killWarning: null,
    activeView: 'live',
    setActiveView: (v) => set({ activeView: v }),

    // settings — the only path components use to read/write risk config and
    // config history (they must never touch api/* directly).
    riskConfig: null,
    configVersions: [],
    settingsLoading: true,
    settingsError: false,

    loadSettings: async () => {
      // Already hydrated: re-entering the view is instant. `settingsLoaded`
      // stays false after a failure, so a retry re-fetches.
      if (settingsLoaded) return
      set({ settingsLoading: true, settingsError: false })
      try {
        const [riskConfig, configVersions] = await Promise.all([
          realTradingApi.getRiskConfig(),
          realTradingApi.getConfigVersions(),
        ])
        settingsLoaded = true
        set({ riskConfig, configVersions, settingsLoading: false })
      } catch {
        set({ settingsError: true, settingsLoading: false })
      }
    },

    saveRiskConfig: async (cfg, reason) => {
      try {
        // The server mints the version (id/changedAt/diffs); the log is
        // display-only — diff params render opaquely, never mapped to fields.
        const version = await realTradingApi.saveRiskConfig(cfg, reason)
        set({ riskConfig: cfg, configVersions: [version, ...get().configVersions] })
        // Re-read server state so the editor reflects any backend
        // coerce/clamp — the echo above stays if the re-fetch fails.
        try {
          set({ riskConfig: await realTradingApi.getRiskConfig() })
        } catch {
          console.warn('Risk config saved, but re-fetching server state failed.')
        }
        return version
      } catch {
        return null
      }
    },

    triggerKillSwitch: async () => {
      set({ killWarning: null })
      try {
        await realTradingApi.triggerKillSwitch()
      } catch (err) {
        // 503 = the pause DID take effect but some closes failed: stay paused
        // and carry the failed-ticket list from the error detail as a warning.
        if (isApiError(err) && err.status === 503) {
          set({ systemState: 'paused', killWarning: failedTickets(err.detail) })
          return
        }
        throw err
      }
      // Positions empty out via the subsequent server position_update — the
      // server is the truth; never clear them locally here.
      set({ systemState: 'paused' })
    },

    // Positions cleared by the kill switch are not restored on resume.
    resumeTrading: async () => {
      await realTradingApi.resumeTrading()
      set({ systemState: 'running', killWarning: null })
    },
  }
})

/** Expired-session logout: token cleared, socket torn down, login notified. */
function logoutExpired(): void {
  clearAuth()
  clearLegacySession()
  disconnect()
  useAppStore.setState({ isAuthenticated: false, sessionExpired: true })
}

// 401 on an authenticated REST request, or a 4401 socket close, both mean the
// token is dead — route through the expired-session logout (re-login, no retry).
onRestUnauthorized(logoutExpired)
onSocketUnauthorized(logoutExpired)

// Socket system_state events keep this store's mirror in sync (the market
// store wires its own side separately).
subscribe((event) => {
  if (event.type === 'system_state') {
    useAppStore.setState({ systemState: event.state })
  }
})
