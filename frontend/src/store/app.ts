import { create } from 'zustand'
import type { ConfigVersion, RiskConfig } from '../api/contract'
import { mockApi, setOpenPositions } from '../api/mock/rest'
import { useMarketStore } from './market'

export type Theme = 'dark' | 'light'
export type SystemState = 'running' | 'paused'
export type ViewId = 'live' | 'backtest' | 'audit' | 'settings'

interface AppState {
  theme: Theme
  setTheme: (t: Theme) => void
  isAuthenticated: boolean
  login: (password: string) => boolean
  logout: () => void
  systemState: SystemState
  setSystemState: (s: SystemState) => void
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

export interface AuthState {
  isAuthenticated: boolean
  login: (password: string) => boolean
  logout: () => void
}

function readAuth(): boolean {
  try {
    return localStorage.getItem('xau-session') === 'authenticated'
  } catch {
    return false
  }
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
    // auth (mock for Phase 1 — backend enforces the real .env credential later)
    isAuthenticated: readAuth(),
    login: (_password) => {
      try {
        localStorage.setItem('xau-session', 'authenticated')
      } catch {
        // localStorage unavailable — session applies for this session only
      }
      set({ isAuthenticated: true })
      return true
    },
    logout: () => {
      try {
        localStorage.removeItem('xau-session')
      } catch {
        // ignore
      }
      set({ isAuthenticated: false })
    },
    // kill switch mirrors here too so the dock/topbar react globally;
    // market store also mirrors systemState via mockApi.onSystemStateChange — keep both in sync
    systemState: 'running',
    setSystemState: (s) => set({ systemState: s }),
    activeView: 'live',
    setActiveView: (v) => set({ activeView: v }),

    // settings — the only path components use to read/write risk config and
    // config history (they must never touch api/mock/* directly).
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
          mockApi.getRiskConfig(),
          mockApi.getConfigVersions(),
        ])
        settingsLoaded = true
        set({ riskConfig, configVersions, settingsLoading: false })
      } catch {
        set({ settingsError: true, settingsLoading: false })
      }
    },

    saveRiskConfig: async (cfg, reason) => {
      try {
        const version = await mockApi.saveRiskConfig(cfg, reason)
        set({ riskConfig: cfg, configVersions: [version, ...get().configVersions] })
        return version
      } catch {
        return null
      }
    },

    triggerKillSwitch: async () => {
      await mockApi.triggerKillSwitch()
      setOpenPositions([])
      useMarketStore.setState({ positions: [] })
      set({ systemState: 'paused' })
    },

    // Positions cleared by the kill switch are not restored on resume.
    resumeTrading: async () => {
      await mockApi.resumeTrading()
      set({ systemState: 'running' })
    },
  }
})
