import type { BacktestParams, BacktestStats } from '@/api/contract'
import { cn } from '@/lib/utils'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { CountUp } from '@/components/motion/CountUp'
import { fmtUsd } from '@/components/audit/format'

interface StatsPanelProps {
  stats: BacktestStats
  runDurationMs?: number
  params?: BacktestParams
}

const pct = (v: number) => `${(v * 100).toFixed(1)}%`
const num2 = (v: number) => v.toFixed(2)
const int = (v: number) => Math.round(v).toLocaleString('en-US')
const usd = (v: number) => fmtUsd(v)

/** Drawdown bands: comfortable / watch / breach (gate is 5%). */
function drawdownTone(pctValue: number): string {
  if (pctValue >= 10) return 'text-loss'
  if (pctValue >= 5) return 'text-amber-500 dark:text-amber-400'
  return 'text-foreground'
}

function winRateTone(rate: number): string {
  if (rate >= 0.55) return 'text-profit'
  if (rate <= 0.45) return 'text-loss'
  return 'text-foreground'
}

function ratioTone(v: number): string {
  if (v >= 1) return 'text-foreground'
  return 'text-loss'
}

interface StatProps {
  label: string
  value: number
  formatter: (v: number) => string
  tone?: string
  hint?: string
  primary?: boolean
}

function Stat({ label, value, formatter, tone, hint, primary }: StatProps) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <p className="font-mono text-[10px] tracking-wide text-muted-foreground uppercase">
        {label}
      </p>
      <CountUp
        value={value}
        formatter={formatter}
        className={cn(
          'font-serif leading-none',
          primary ? 'text-2xl' : 'text-lg',
          tone ?? 'text-foreground',
        )}
      />
      {hint ? <p className="text-[10px] text-muted-foreground">{hint}</p> : null}
    </div>
  )
}

function Param({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <p className="font-mono text-[10px] tracking-wide text-muted-foreground uppercase">
        {label}
      </p>
      <p className="truncate font-mono font-numeric text-[12px] text-foreground">{value}</p>
    </div>
  )
}

export function StatsPanel({ stats, runDurationMs, params }: StatsPanelProps) {
  const sharpeTone = stats.sharpe < 0 ? 'text-loss' : 'text-foreground'
  const sortinoTone = stats.sortino < 0 ? 'text-loss' : 'text-foreground'
  const secs = runDurationMs != null ? runDurationMs / 1000 : null

  return (
    <Card data-view-card>
      <CardHeader>
        <CardTitle className="font-serif">Statistics</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div className="grid grid-cols-2 gap-x-4 gap-y-4 sm:grid-cols-3">
          <Stat
            label="Net P&L"
            value={stats.netPnl}
            formatter={usd}
            primary
            tone={stats.netPnl > 0 ? 'text-profit' : stats.netPnl < 0 ? 'text-loss' : undefined}
            hint={`${stats.totalTrades} trades`}
          />
          <Stat
            label="Max drawdown"
            value={stats.maxDrawdownPct}
            formatter={(v) => `${v.toFixed(2)}%`}
            primary
            tone={drawdownTone(stats.maxDrawdownPct)}
            hint="peak → trough"
          />
          <Stat
            label="Win rate"
            value={stats.winRate * 100}
            formatter={(v) => `${v.toFixed(1)}%`}
            primary
            tone={winRateTone(stats.winRate)}
            hint="closed trades"
          />
        </div>

        {params ? (
          <>
            <div className="h-px bg-border" />
            <div className="grid grid-cols-2 gap-x-4 gap-y-4 sm:grid-cols-3 lg:grid-cols-4">
              <Param label="Risk per trade" value={`${params.riskPct}%`} />
              <Param label="Kelly fraction" value={params.kellyFraction.toFixed(2)} />
              <Param label="Sessions" value={params.sessionWindows.join(', ')} />
              <Param label="Bias timeframe" value={params.biasTimeframe} />
              <Param label="Entry timeframe" value={params.entryTimeframe} />
              <Param
                label="Trailing stop"
                value={params.trailingStop ? 'Enabled' : 'Disabled'}
              />
              <Param label="ATR period" value={String(params.atrPeriod)} />
              <Param label="Method" value={params.method ?? 'detector_only'} />
            </div>
          </>
        ) : null}

        <div className="h-px bg-border" />

        <div className="grid grid-cols-2 gap-x-4 gap-y-4 sm:grid-cols-3 lg:grid-cols-5">
          <Stat label="Sharpe" value={stats.sharpe} formatter={num2} tone={sharpeTone} />
          <Stat label="Sortino" value={stats.sortino} formatter={num2} tone={sortinoTone} />
          <Stat label="Payoff ratio" value={stats.payoffRatio} formatter={num2} />
          <Stat
            label="Profit factor"
            value={stats.profitFactor}
            formatter={num2}
            tone={ratioTone(stats.profitFactor)}
          />
          <Stat label="Trades" value={stats.totalTrades} formatter={int} />
        </div>

        {secs != null ? (
          <p className="font-mono font-numeric text-[11px] text-muted-foreground">
            Completed in {secs.toFixed(1)}s · {pct(stats.winRate)} win rate · payoff{' '}
            {num2(stats.payoffRatio)}
          </p>
        ) : null}
      </CardContent>
    </Card>
  )
}
