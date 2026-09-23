import { useEffect, useState } from 'react'
import { Home, MoonStar } from 'lucide-react'
import { cn } from '@/lib/utils'
import { CountUp } from '@/components/motion/CountUp'
import { Skeleton } from '@/components/ui/skeleton'
import { ThemeToggle } from '@/components/shell/ThemeToggle'
import { useAppStore } from '@/store/app'
import { useConnectionStore } from '@/store/connection'
import { useMarketStore } from '@/store/market'
import { useCreditsStore, CREDITS_POLL_MS } from '@/store/credits'
import { sessionForHourUtc } from '@/lib/session'
import { ThresholdBar, exportLossRatio } from '@/lib/threshold'
import type { TradingSession } from '@/api/contract'
import { SESSION_LABELS, fmtUsdPlain } from '@/components/audit/format'

type SessionInfo = { session: TradingSession; label: string }

function gmtClock(d: Date): string {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getUTCHours())}:${p(d.getUTCMinutes())}:${p(d.getUTCSeconds())}`
}

const usd = (v: number) =>
  `${v < 0 ? '−' : ''}$${Math.abs(v).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`

/** Human data-age for the stream readout — ms-granular when fresh. */
function fmtAge(ageMs: number): string {
  if (ageMs < 1000) return `${Math.max(0, Math.round(ageMs))}ms`
  if (ageMs < 60_000) return `${(ageMs / 1000).toFixed(1)}s`
  return `${Math.floor(ageMs / 60_000)}m ${Math.floor((ageMs % 60_000) / 1000)}s`
}

export function TopBar() {
  const systemState = useAppStore((s) => s.systemState)
  const activeView = useAppStore((s) => s.activeView)
  const setActiveView = useAppStore((s) => s.setActiveView)
  const account = useMarketStore((s) => s.account)
  const connStatus = useConnectionStore((s) => s.status)
  const lastEventAt = useConnectionStore((s) => s.lastEventAt)
  const credits = useCreditsStore((s) => s.credits)
  const refreshCredits = useCreditsStore((s) => s.refresh)
  const [clock, setClock] = useState(() => new Date())

  useEffect(() => {
    const id = setInterval(() => setClock(new Date()), 1000)
    return () => clearInterval(id)
  }, [])

  useEffect(() => {
    void refreshCredits()
    const id = setInterval(() => void refreshCredits(), CREDITS_POLL_MS)
    return () => clearInterval(id)
  }, [refreshCredits])

  const hour = clock.getUTCHours()
  const info: SessionInfo = { session: sessionForHourUtc(hour), label: SESSION_LABELS[sessionForHourUtc(hour)] }
  const paused = systemState === 'paused'

  const dailyPnl = account?.dailyPnl ?? 0
  const dailyRatio = account
    ? exportLossRatio(dailyPnl, account.equity * (account.dailyLossCapPct / 100))
    : 0
  const ddRatio = account ? account.drawdownPct / account.drawdownGatePct : 0

  const dataAgeMs = lastEventAt == null ? null : clock.getTime() - lastEventAt
  const stale = dataAgeMs != null && dataAgeMs > 5000

  return (
    <header
      className={cn(
        'fixed inset-x-0 top-0 z-40 flex h-11 items-center gap-2 border-b bg-background/80 px-3 backdrop-blur-xl md:gap-6 md:px-4',
      )}
    >
      {/* (a) wordmark + system state pill */}
      <div className="flex shrink-0 items-center gap-3">
        <button
          type="button"
          aria-label="Home"
          title="Home"
          onClick={() => setActiveView('live')}
          className={cn(
            'inline-flex size-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground',
            activeView === 'live' && 'text-foreground',
          )}
        >
          <Home className="size-4" strokeWidth={1.5} />
        </button>
        <span className="font-serif text-sm tracking-tight">XAU/USD</span>
        <span className="flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] leading-none text-muted-foreground">
          <span
            className={cn(
              'size-1.5 rounded-full',
              paused ? 'bg-loss' : 'motion-safe:animate-pulse bg-profit',
            )}
          />
          {paused ? 'Paused' : 'Running'}
        </span>
      </div>

      {/* (b) session clock */}
      <div className="flex shrink-0 items-center gap-2 text-xs">
        {info.session === 'rollover' ? (
          <MoonStar className="size-3.5 text-muted-foreground" strokeWidth={1.5} />
        ) : null}
        <span className="leading-none text-muted-foreground hidden sm:inline">{info.label}</span>
        <span className="leading-none font-numeric tabular-nums">{gmtClock(clock)} GMT</span>
      </div>

      <div className="flex-1" />

      {/* data-age readout — a stalled stream is visible even while "live" */}
      <div
        className="hidden shrink-0 items-center gap-1.5 text-xs sm:flex"
        title={
          connStatus === 'live'
            ? 'Time since the last stream event'
            : `Stream ${connStatus} — last event shown`
        }
      >
        <span
          aria-hidden
          className={cn(
            'size-1.5 rounded-full',
            connStatus === 'live' && !stale && 'bg-profit motion-safe:animate-pulse',
            (connStatus !== 'live' || stale) && 'bg-loss',
          )}
        />
        <span className="leading-none font-numeric tabular-nums text-muted-foreground">
          {dataAgeMs == null ? 'no data yet' : `data ${fmtAge(dataAgeMs)} old`}
        </span>
      </div>

      {/* (c) daily P&L + (d) drawdown + (e) equity/balance */}
      {account ? (
        <>
          <div className="hidden shrink-0 flex-col justify-center gap-0.5 text-xs lg:flex">
            <span className="flex items-baseline gap-1.5">
              <span className="text-[10px] text-muted-foreground">Daily P&amp;L</span>
              <CountUp value={dailyPnl} formatter={usd} />
            </span>
            <ThresholdBar ratio={dailyRatio} />
          </div>
          <div className="hidden shrink-0 flex-col justify-center gap-0.5 text-xs lg:flex">
            <span className="flex items-baseline gap-1.5">
              <span className="text-[10px] text-muted-foreground">Drawdown</span>
              <CountUp value={account.drawdownPct} formatter={(v) => `${v.toFixed(2)}%`} />
            </span>
            <ThresholdBar ratio={ddRatio} />
          </div>
          <div className="hidden shrink-0 flex-col justify-center gap-0.5 text-xs lg:flex">
            <span className="flex items-baseline gap-1.5">
              <span className="text-[10px] text-muted-foreground">Equity</span>
              <CountUp value={account.equity} formatter={usd} className="leading-none font-numeric" />
            </span>
            <span className="flex items-baseline gap-1.5">
              <span className="text-[10px] text-muted-foreground">Balance</span>
              <CountUp value={account.balance} formatter={usd} className="leading-none font-numeric" />
            </span>
          </div>
        </>
      ) : (
        <>
          <Skeleton className="hidden h-6 w-20 lg:block" />
          <Skeleton className="hidden h-6 w-24 lg:block" />
          <Skeleton className="hidden h-6 w-28 lg:block" />
        </>
      )}

      {/* AI Gateway credit balance — kept fresh by the poll above */}
      <div
        className="hidden shrink-0 flex-col justify-center gap-0.5 text-xs lg:flex"
        title={credits != null && credits.error != null ? credits.error : undefined}
      >
        <span className="text-[10px] text-muted-foreground">AI credits</span>
        <span
          className={cn(
            'leading-none font-numeric tabular-nums',
            credits != null && credits.error != null && 'text-muted-foreground',
          )}
        >
          {credits == null ? '—' : fmtUsdPlain(credits.balance)}
        </span>
      </div>

      {/* (f) theme toggle */}
      <ThemeToggle />
    </header>
  )
}