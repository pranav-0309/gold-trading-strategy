/**
 * AccountCard — balance/equity readouts plus the three risk-cap telemetry rows
 * (open risk vs 3%, daily P&L vs 4% cap, drawdown vs 5% gate). Each row pairs a
 * mono value with a micro threshold bar: neutral, amber at >=70%, red at >=90%.
 */
import { Wallet } from 'lucide-react'
import type { AccountSummary } from '@/api/contract'
import { cn } from '@/lib/utils'
import { CountUp } from '@/components/motion/CountUp'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { ThresholdBar, exportLossRatio } from '@/lib/threshold'
import { fmtUsd } from '@/components/audit/format'

interface AccountCardProps {
  account: AccountSummary | null
}

interface RiskRowProps {
  label: string
  value: number
  formatter: (v: number) => string
  /** 0..1 fraction of the cap/gate consumed. */
  ratio: number
  detail: string
  tone?: 'profit' | 'loss'
}

function RiskRow({ label, value, formatter, ratio, detail, tone }: RiskRowProps) {
  const pct = Number.isFinite(ratio) ? Math.round(Math.min(1, Math.max(0, ratio)) * 100) : 0
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-xs text-muted-foreground">{label}</span>
        <span className="flex items-baseline gap-2">
          <span
            className={cn(
              'font-mono text-xs text-foreground',
              tone === 'profit' && 'text-profit',
              tone === 'loss' && 'text-loss',
            )}
          >
            <CountUp value={value} formatter={formatter} />
          </span>
          <span className="w-24 text-right font-mono text-[10px] text-muted-foreground">
            {detail}
          </span>
        </span>
      </div>
      <ThresholdBar ratio={ratio} className="w-full" />
      <span className="sr-only">{`${pct}% of limit consumed`}</span>
    </div>
  )
}

function StatRow({ label, value }: { label: string; value: number }) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-[10px] tracking-wide text-muted-foreground uppercase">{label}</span>
      <CountUp
        value={value}
        formatter={fmtUsd}
        className="font-mono text-sm text-foreground"
      />
    </div>
  )
}

export function AccountCard({ account }: AccountCardProps) {
  return (
    <Card data-view-card className="h-full gap-3">
      <CardHeader className="pb-0">
        <CardTitle className="flex items-center gap-2 font-serif text-base">
          <Wallet strokeWidth={1.5} className="size-4 text-muted-foreground" />
          Account
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-1 flex-col justify-center gap-6">
        {account === null ? (
          <>
            <div className="grid grid-cols-2 gap-3">
              <Skeleton className="h-10 w-full" />
              <Skeleton className="h-10 w-full" />
            </div>
            <div className="flex flex-col gap-3.5">
              {Array.from({ length: 3 }).map((_, i) => (
                <div key={i} className="flex flex-col gap-1.5">
                  <Skeleton className="h-4 w-full" />
                  <Skeleton className="h-[3px] w-full" />
                </div>
              ))}
            </div>
          </>
        ) : (
          <>
            <div className="grid grid-cols-2 gap-3">
              <StatRow label="Balance" value={account.balance} />
              <StatRow label="Equity" value={account.equity} />
            </div>

            <div className="flex flex-col gap-3.5">
              <RiskRow
                label="Open risk"
                value={account.openRiskPct}
                formatter={(v) => `${v.toFixed(2)}%`}
                ratio={
                  account.openRiskCapPct > 0 ? account.openRiskPct / account.openRiskCapPct : 0
                }
                detail={`cap ${account.openRiskCapPct}%`}
              />
              <RiskRow
                label="Daily P&L"
                value={account.dailyPnl}
                formatter={fmtUsd}
                tone={account.dailyPnl > 0 ? 'profit' : account.dailyPnl < 0 ? 'loss' : undefined}
                ratio={exportLossRatio(
                  account.dailyPnl,
                  account.equity * (account.dailyLossCapPct / 100),
                )}
                detail={`cap ${account.dailyLossCapPct}%`}
              />
              <RiskRow
                label="Drawdown"
                value={account.drawdownPct}
                formatter={(v) => `${v.toFixed(2)}%`}
                ratio={
                  account.drawdownGatePct > 0
                    ? account.drawdownPct / account.drawdownGatePct
                    : 0
                }
                detail={`gate ${account.drawdownGatePct}%`}
              />
            </div>
          </>
        )}
      </CardContent>
    </Card>
  )
}
