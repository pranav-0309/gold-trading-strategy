import { useEffect, useMemo, useState } from 'react'
import { Ban, FlaskConical, TriangleAlert } from 'lucide-react'
import type { BacktestParams } from '@/api/contract'
import { DEFAULT_RISK_CONFIG, TRADING_SESSIONS } from '@/api/contract'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { EmptyState, ErrorState } from '@/components/audit/bits'
import { StaggerIn } from '@/components/audit/StaggerIn'
import { ParamsForm } from '@/components/backtest/ParamsForm'
import { RunProgress } from '@/components/backtest/RunProgress'
import { StatsPanel } from '@/components/backtest/StatsPanel'
import { HoldoutPanel } from '@/components/backtest/HoldoutPanel'
import { TradeList } from '@/components/backtest/TradeList'
import { RunHistory } from '@/components/backtest/RunHistory'
import { EquityChart } from '@/components/charts/EquityChart'
import { DrawdownChart } from '@/components/charts/DrawdownChart'
import { useBacktestStore } from '@/store/backtest'

function pad2(n: number): string {
  return String(n).padStart(2, '0')
}

/** yyyy-mm-dd (UTC), `days` back from today. */
function isoDaysAgo(days: number): string {
  const d = new Date(Date.now() - days * 86_400_000)
  return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}`
}

const DEFAULT_PARAMS: BacktestParams = {
  riskPct: DEFAULT_RISK_CONFIG.riskPerTradePct,
  kellyFraction: DEFAULT_RISK_CONFIG.kellyFraction,
  sessionWindows: [...TRADING_SESSIONS],
  biasTimeframe: 'H4',
  entryTimeframe: 'M15',
  trailingStop: DEFAULT_RISK_CONFIG.trailingStopEnabled,
  dateFrom: isoDaysAgo(75),
  dateTo: isoDaysAgo(3),
  atrPeriod: 14,
  autoBackfill: true,
  method: 'multi_agent',
}

/** yyyy-mm-dd -> UTC epoch ms; null when unparseable. */
function dateMs(v: string): number | null {
  if (!v) return null
  const ms = Date.parse(`${v}T00:00:00Z`)
  return Number.isNaN(ms) ? null : ms
}

/** Unix seconds -> yyyy-mm-dd (UTC); null when missing. */
function fmtCoverageSec(sec: number | null | undefined): string | null {
  if (sec == null) return null
  const d = new Date(sec * 1000)
  if (Number.isNaN(d.getTime())) return null
  return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}`
}

/** "Requested {dateFrom}..{dateTo} · Loaded {historyFrom}..{historyTo}" or null. */
function coverageLine(run: { params: BacktestParams; provenance?: { historyFrom?: number | null; historyTo?: number | null } | null }): string | null {
  const from = fmtCoverageSec(run.provenance?.historyFrom)
  const to = fmtCoverageSec(run.provenance?.historyTo)
  if (from == null || to == null) return null
  return `Requested ${run.params.dateFrom.slice(0, 10)}..${run.params.dateTo.slice(0, 10)} · Loaded ${from}..${to}`
}

export default function BacktestView() {
  const [params, setParams] = useState<BacktestParams>(DEFAULT_PARAMS)

  const historyRows = useBacktestStore((s) => s.historyRows)
  const historyLoading = useBacktestStore((s) => s.historyLoading)
  const historyError = useBacktestStore((s) => s.historyError)
  const loadHistory = useBacktestStore((s) => s.loadHistory)
  const running = useBacktestStore((s) => s.running)
  const progress = useBacktestStore((s) => s.progress)
  const displayed = useBacktestStore((s) => s.displayed)
  const detailLoading = useBacktestStore((s) => s.detailLoading)
  const detailError = useBacktestStore((s) => s.detailError)
  const startError = useBacktestStore((s) => s.startError)
  const conflictRunId = useBacktestStore((s) => s.conflictRunId)
  const start = useBacktestStore((s) => s.start)
  const cancel = useBacktestStore((s) => s.cancel)
  const select = useBacktestStore((s) => s.select)
  const retryDisplayed = useBacktestStore((s) => s.retryDisplayed)
  const clearStartError = useBacktestStore((s) => s.clearStartError)
  const clearConflict = useBacktestStore((s) => s.clearConflict)
  const teardown = useBacktestStore((s) => s.teardown)

  useEffect(() => {
    void loadHistory()
    return () => teardown()
  }, [loadHistory, teardown])

  const dateError = useMemo(() => {
    const from = dateMs(params.dateFrom)
    const to = dateMs(params.dateTo)
    if (from == null || to == null) return 'Both dates are required'
    if (from >= to) return 'From date must be before to date'
    return null
  }, [params.dateFrom, params.dateTo])

  const conflictRun = useMemo(
    () => historyRows.find((r) => r.id === conflictRunId) ?? null,
    [historyRows, conflictRunId],
  )

  const xDomain = useMemo<[number, number] | undefined>(() => {
    const curve = displayed?.equityCurve
    if (!curve || curve.length < 2) return undefined
    return [curve[0].t, curve[curve.length - 1].t]
  }, [displayed])

  const run = () => {
    if (dateError != null) return
    if (params.sessionWindows.length === 0) return
    if (params.biasTimeframe !== 'H4' || params.entryTimeframe !== 'M15') return
    void start(params)
  }

  const completed =
    !running && !detailLoading && !detailError && displayed?.status === 'complete' && displayed.stats
      ? { run: displayed, stats: displayed.stats }
      : null
  const failed = !running && !detailLoading && displayed?.status === 'failed' ? displayed : null
  const cancelled =
    !running && !detailLoading && !detailError && displayed?.status === 'cancelled'
      ? displayed
      : null
  const showEmpty = completed == null && failed == null && cancelled == null
  const neverRan =
    showEmpty && !historyLoading && !historyError && historyRows.length === 0

  return (
    <div className="mx-auto max-w-[1600px] px-4 py-6">
      <div className="grid grid-cols-12 gap-4">
        {/* Left — parameters + run history */}
        <div className="col-span-12 flex flex-col gap-4 lg:col-span-4">
          <ParamsForm
            params={params}
            onChange={(next) => {
              if (startError) clearStartError()
              setParams(next)
            }}
            onRun={run}
            running={running}
            dateError={dateError}
          />
          {startError ? (
            <p role="alert" className="text-[11px] text-loss">
              {startError}
            </p>
          ) : null}
          <RunHistory
            runs={historyRows}
            loading={historyLoading}
            error={historyError}
            onRetry={() => void loadHistory()}
            selectedId={displayed?.id ?? null}
            onSelect={(r) => void select(r)}
          />
        </div>

        {/* Right — results */}
        <div className="col-span-12 flex flex-col gap-4 lg:col-span-8">
          {conflictRunId ? (
            <Card data-view-card>
              <CardContent className="flex flex-col gap-2">
                <p className="text-sm text-foreground">A backtest is already running</p>
                <p className="text-xs text-muted-foreground">
                  The server runs one backtest at a time — there is no queue.
                  {conflictRun ? ' Pick up the in-progress run below.' : ''}
                </p>
                <div className="flex gap-2">
                  {conflictRun ? (
                    <Button
                      type="button"
                      size="sm"
                      onClick={() => {
                        clearConflict()
                        void select(conflictRun)
                      }}
                    >
                      View in-progress run
                    </Button>
                  ) : null}
                  <Button type="button" variant="outline" size="sm" onClick={clearConflict}>
                    Dismiss
                  </Button>
                </div>
              </CardContent>
            </Card>
          ) : null}
          {running ? (
            <RunProgress
              progress={progress}
              status={displayed?.status === 'queued' ? 'queued' : 'running'}
              startedAt={displayed?.startedAt}
              provenance={displayed?.provenance ?? null}
              onCancel={() => void cancel()}
            />
          ) : detailLoading ? (
            <Card data-view-card>
              <CardContent className="flex flex-col gap-2">
                <Skeleton className="h-8 w-1/3" />
                <Skeleton className="h-40 w-full" />
                <Skeleton className="h-40 w-full" />
              </CardContent>
            </Card>
          ) : detailError ? (
            <Card data-view-card>
              <CardContent>
                <ErrorState label="run details" onRetry={() => void retryDisplayed()} />
              </CardContent>
            </Card>
          ) : completed ? (
            <StaggerIn className="flex flex-col gap-4" stagger={0.05}>
              {coverageLine(completed.run) ? (
                <p className="font-mono text-[11px] text-muted-foreground">
                  {coverageLine(completed.run)}
                </p>
              ) : null}
              <StatsPanel
                stats={completed.stats}
                params={completed.run.params}
                runDurationMs={
                  completed.run.finishedAt != null
                    ? completed.run.finishedAt - completed.run.startedAt
                    : undefined
                }
              />

              <HoldoutPanel provenance={completed.run.provenance} />

              <Card data-view-chart>
                <CardContent className="flex flex-col gap-2">
                  <p className="font-mono text-[10px] tracking-wide text-muted-foreground uppercase">
                    Equity curve
                  </p>
                  <EquityChart data={completed.run.equityCurve ?? []} xDomain={xDomain} />
                </CardContent>
              </Card>

              <Card data-view-chart>
                <CardContent className="flex flex-col gap-2">
                  <p className="font-mono text-[10px] tracking-wide text-muted-foreground uppercase">
                    Drawdown
                  </p>
                  <DrawdownChart data={completed.run.drawdownCurve ?? []} xDomain={xDomain} />
                </CardContent>
              </Card>

              <TradeList trades={completed.run.trades ?? []} />
            </StaggerIn>
          ) : failed ? (
            <Card data-view-card>
              <CardContent>
                <EmptyState
                  icon={TriangleAlert}
                  title={failed.error?.message ? `Run failed — ${failed.error.message}` : 'Run failed'}
                  hint="The run failed before producing results."
                />
              </CardContent>
            </Card>
          ) : cancelled ? (
            <Card data-view-card>
              <CardContent>
                <EmptyState
                  icon={Ban}
                  title="Run cancelled"
                  hint={`Stopped at ${Math.round(cancelled.progress * 100)}% — adjust parameters and run again`}
                />
              </CardContent>
            </Card>
          ) : showEmpty && neverRan ? (
            <Card data-view-card>
              <CardContent>
                <EmptyState
                  icon={FlaskConical}
                  title="No backtests yet"
                  hint="Run a backtest to see the equity curve, drawdown and the full trade ledger"
                  action={
                    <Button type="button" size="sm" onClick={run} disabled={dateError != null}>
                      Run a backtest
                    </Button>
                  }
                />
              </CardContent>
            </Card>
          ) : showEmpty ? (
            <Card data-view-card>
              <CardContent>
                <EmptyState
                  icon={FlaskConical}
                  title="Configure parameters and run a backtest"
                  hint="Results appear here: equity curve, drawdown and the full trade ledger"
                />
              </CardContent>
            </Card>
          ) : null}
        </div>
      </div>
    </div>
  )
}
