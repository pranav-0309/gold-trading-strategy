import type { BacktestProvenance } from '@/api/contract'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { cn } from '@/lib/utils'

interface HoldoutPanelProps {
  provenance?: BacktestProvenance | null
}

const num2 = (v: number) => v.toFixed(2)
const usd = (v: number) => `${v >= 0 ? '+' : '−'}$${Math.abs(v).toLocaleString('en-US', { maximumFractionDigits: 0 })}`

/** Phase 1 honest-evaluation surface: fixed-holdout OOS split + config hash. */
function MetricGrid({ title, m }: { title: string; m: Record<string, unknown> | null | undefined }) {
  if (!m) return null
  const entries: Array<[string, unknown]> = (
    [
      ['Net P&L', m.netPnl],
      ['Trades', m.totalTrades],
      ['Win rate', m.winRate],
      ['Max DD %', m.maxDrawdownPct],
      ['Profit factor', m.profitFactor],
    ] as Array<[string, unknown]>
  ).filter(([, v]) => typeof v === 'number')
  if (entries.length === 0) return null
  return (
    <div className="flex flex-col gap-2">
      <p className="font-mono text-[10px] tracking-wide text-muted-foreground uppercase">{title}</p>
      <div className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-5">
        {entries.map(([label, raw]) => {
          const v = raw as number
          const isPct = label.includes('%') || label === 'Win rate'
          const text = label === 'Net P&L' ? usd(v) : isPct ? `${(v * 100).toFixed(1)}%` : num2(v)
          return (
            <div key={label} className="flex min-w-0 flex-col gap-0.5">
              <p className="font-mono text-[10px] tracking-wide text-muted-foreground uppercase">
                {label}
              </p>
              <p
                className={cn(
                  'truncate font-mono font-numeric text-[12px]',
                  label === 'Net P&L' ? (v >= 0 ? 'text-profit' : 'text-loss') : 'text-foreground',
                )}
              >
                {text}
              </p>
            </div>
          )
        })}
      </div>
    </div>
  )
}

/**
 * Shows the Phase-1 out-of-sample evidence a run carries: the fixed holdout's
 * in-sample vs out-of-sample split, the canonical config hash, and whether this
 * run is a re-run duplicate of an identical config. Rendered only when the run
 * has the provenance; absent for legacy runs (honest, not a fabricated zero).
 */
export function HoldoutPanel({ provenance }: HoldoutPanelProps) {
  const holdout = provenance?.holdout ?? null
  const hash = provenance?.config_hash
  const duplicateOf = provenance?.duplicate_of
  if (!holdout && !hash) return null

  return (
    <Card data-view-card>
      <CardHeader>
        <CardTitle className="font-serif">Out-of-sample evidence</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {holdout?.in_sample || holdout?.out_of_sample ? (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <MetricGrid title="In-sample" m={holdout?.in_sample} />
            <MetricGrid title="Out-of-sample (holdout)" m={holdout?.out_of_sample} />
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">
            No fixed holdout on this run (window predates or does not span the holdout boundary).
          </p>
        )}
        <div className="h-px bg-border" />
        <div className="flex flex-wrap gap-x-6 gap-y-1 font-mono text-[11px] text-muted-foreground">
          {hash ? <span>config hash {hash.slice(0, 12)}</span> : null}
          {duplicateOf ? (
            <span className="text-amber-500 dark:text-amber-400">
              duplicate of {duplicateOf.slice(0, 8)}
            </span>
          ) : (
            <span>unique config</span>
          )}
        </div>
      </CardContent>
    </Card>
  )
}
