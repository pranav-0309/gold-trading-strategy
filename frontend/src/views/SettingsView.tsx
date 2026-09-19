import { useEffect } from 'react'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { Toaster } from '@/components/ui/sonner'
import { ErrorState } from '@/components/audit/bits'
import { RiskEditor } from '@/components/settings/RiskEditor'
import { KillSwitchCard } from '@/components/settings/KillSwitchCard'
import { LoopControlCard } from '@/components/settings/LoopControlCard'
import { AgentConfigCard } from '@/components/settings/AgentConfigCard'
import { VersionLog } from '@/components/settings/VersionLog'
import { useAppStore } from '@/store/app'

export default function SettingsView() {
  const config = useAppStore((s) => s.riskConfig)
  const versions = useAppStore((s) => s.configVersions)
  const loading = useAppStore((s) => s.settingsLoading)
  const error = useAppStore((s) => s.settingsError)
  const loadSettings = useAppStore((s) => s.loadSettings)

  useEffect(() => {
    void loadSettings()
  }, [loadSettings])

  const retry = () => void loadSettings()

  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-8 px-4 py-6">
      {/* 1. Risk parameters editor */}
      <section data-view-card>
        <Card>
          <CardHeader>
            <CardTitle className="font-serif text-xl">Risk Controls</CardTitle>
            <CardDescription>
              Position-sizing and drawdown limits enforced by the Risk Agent on
              every entry.
            </CardDescription>
          </CardHeader>
          <CardContent>
            {error ? (
              <ErrorState label="risk configuration" onRetry={retry} />
            ) : config ? (
              <RiskEditor config={config} />
            ) : (
              <div className="flex flex-col gap-5">
                {Array.from({ length: 8 }).map((_, i) => (
                  <Skeleton key={i} className="h-8 w-full" />
                ))}
              </div>
            )}
          </CardContent>
        </Card>
      </section>

      {/* 2. Kill switch */}
      <section data-view-card>
        <Card className="border-0">
          <CardContent className="p-4">
            <div className="mb-4">
              <h2 className="font-serif text-xl">Kill Switch</h2>
              <p className="mt-1 text-xs text-muted-foreground">
                Manual emergency stop — immediate, global, hold-to-confirm.
              </p>
            </div>
            <KillSwitchCard />
          </CardContent>
        </Card>
      </section>

      {/* 3. Agent / LLM configuration */}
      <section data-view-card>
        <Card>
          <CardHeader>
            <CardTitle className="font-serif text-xl">Agent Configuration</CardTitle>
            <CardDescription>
              Model routing and sampling per pipeline role (technical → forecast
              → macro → trader → risk).
            </CardDescription>
          </CardHeader>
          <CardContent>
            <AgentConfigCard />
          </CardContent>
        </Card>
      </section>

      {/* 4. Live loop — entries on/off, positions stay managed */}
      <section data-view-card>
        <Card className="border-0">
          <CardContent className="p-4">
            <div className="mb-4">
              <h2 className="font-serif text-xl">Live Loop</h2>
              <p className="mt-1 text-xs text-muted-foreground">
                Scheduler control — stops new entries, keeps managing positions.
              </p>
            </div>
            <LoopControlCard />
          </CardContent>
        </Card>
      </section>

      {/* 5. Config change history */}
      <section data-view-card>
        <Card>
          <CardHeader>
            <CardTitle className="font-serif text-xl">Change History</CardTitle>
            <CardDescription>
              Every saved configuration change is version-logged with its diffs
              and reason.
            </CardDescription>
          </CardHeader>
          <CardContent>
            {error ? (
              <ErrorState label="change history" onRetry={retry} />
            ) : (
              <VersionLog versions={versions} loading={loading} />
            )}
          </CardContent>
        </Card>
      </section>

      {/* Toaster mounted within this view (none is mounted app-wide). */}
      <Toaster position="bottom-right" offset={80} />
    </div>
  )
}
