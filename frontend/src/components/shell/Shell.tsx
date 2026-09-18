import { Dock } from '@/components/shell/Dock'
import { ConnectionBanner } from '@/components/shell/ConnectionBanner'
import { TopBar } from '@/components/shell/TopBar'
import { ViewContainer } from '@/components/shell/ViewContainer'
import { useAppStore } from '@/store/app'
import { useMarketStream } from '@/store/market'
import LiveView from '@/views/LiveView'
import BacktestView from '@/views/BacktestView'
import AuditView from '@/views/AuditView'
import SettingsView from '@/views/SettingsView'

const VIEWS = {
  live: LiveView,
  backtest: BacktestView,
  audit: AuditView,
  settings: SettingsView,
} as const

export function Shell() {
  // Subscribe the live stream to the market store — ONCE, at the shell root.
  useMarketStream()

  const activeView = useAppStore((s) => s.activeView)
  const ActiveView = VIEWS[activeView]

  return (
    <div className="flex h-dvh flex-col bg-background text-foreground">
      <TopBar />
      <main className="flex-1 overflow-y-auto pt-11 pb-24">
        <ViewContainer>
          <ActiveView />
        </ViewContainer>
      </main>
      <Dock />
      <ConnectionBanner />
    </div>
  )
}