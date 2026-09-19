import { History } from 'lucide-react'
import type { BacktestRun } from '@/api/contract'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { EmptyState, ErrorState } from '@/components/audit/bits'
import { fmtDate, fmtUsd } from '@/components/audit/format'

interface RunHistoryProps {
  runs: BacktestRun[]
  loading: boolean
  error: boolean
  onRetry: () => void
  selectedId: string | null
  onSelect: (run: BacktestRun) => void
}

const STATUS_LABELS: Record<BacktestRun['status'], string> = {
  queued: 'Queued',
  running: 'Running',
  complete: 'Complete',
  cancelled: 'Cancelled',
  failed: 'Failed',
}

function StatusBadge({ status }: { status: BacktestRun['status'] }) {
  return (
    <Badge
      variant="outline"
      className={cn(
        'text-[10px]',
        status === 'complete' && 'border-profit/40 text-profit',
        status === 'cancelled' && 'border-loss/40 text-loss',
        status === 'failed' && 'border-loss/40 text-loss',
        (status === 'running' || status === 'queued') && 'text-muted-foreground',
      )}
    >
      {STATUS_LABELS[status]}
    </Badge>
  )
}

function fmtCoverageSec(sec: number | null | undefined): string | null {
  if (sec == null) return null
  const d = new Date(sec * 1000)
  if (Number.isNaN(d.getTime())) return null
  const pad = (n: number): string => String(n).padStart(2, '0')
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`
}

function coverageLine(run: BacktestRun): string | null {
  const from = fmtCoverageSec(run.provenance?.historyFrom)
  const to = fmtCoverageSec(run.provenance?.historyTo)
  if (from == null || to == null) return null
  return `Requested ${run.params.dateFrom.slice(0, 10)}..${run.params.dateTo.slice(0, 10)} · Loaded ${from}..${to}`
}

export function RunHistory({ runs, loading, error, onRetry, selectedId, onSelect }: RunHistoryProps) {
  return (
    <Card data-view-card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 font-serif">
          <History strokeWidth={1.5} className="size-4 text-muted-foreground" />
          Run history
        </CardTitle>
      </CardHeader>
      <CardContent className="px-0">
        {error ? (
          <ErrorState label="run history" onRetry={onRetry} />
        ) : loading ? (
          <div className="flex flex-col gap-2 px-4">
            {Array.from({ length: 4 }).map((_, i) => (
              <Skeleton key={i} className="h-16 w-full" />
            ))}
          </div>
        ) : runs.length === 0 ? (
          <EmptyState icon={History} title="No past runs" hint="Run a backtest to start a history" />
        ) : (
          <div className="max-h-[520px] overflow-y-auto">
            <ul className="flex flex-col">
              {runs.map((run) => {
                const selected = run.id === selectedId
                const pnl = run.stats?.netPnl
                return (
                  <li key={run.id}>
                    <button
                      type="button"
                      onClick={() => onSelect(run)}
                      className={cn(
                        'flex w-full flex-col gap-1.5 border-b px-4 py-2.5 text-left transition-colors last:border-b-0',
                        selected ? 'bg-muted/60' : 'hover:bg-muted/40',
                      )}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[11px] text-muted-foreground">
                          {fmtDate(run.startedAt)}
                        </span>
                        <StatusBadge status={run.status} />
                      </div>
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate font-mono text-[11px] text-foreground">
                          {run.params.riskPct}% · {run.params.biasTimeframe}/{run.params.entryTimeframe}
                        </span>
                        {pnl != null ? (
                          <span
                            className={cn(
                              'shrink-0 font-mono font-numeric text-[11px]',
                              pnl > 0 ? 'text-profit' : pnl < 0 ? 'text-loss' : 'text-muted-foreground',
                            )}
                          >
                            {fmtUsd(pnl)}
                          </span>
                        ) : null}
                      </div>
                      <p className="truncate font-mono text-[10px] text-muted-foreground/70">
                        {coverageLine(run) ??
                          `${run.params.dateFrom.slice(0, 10)} → ${run.params.dateTo.slice(0, 10)}`}
                      </p>
                    </button>
                  </li>
                )
              })}
            </ul>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
