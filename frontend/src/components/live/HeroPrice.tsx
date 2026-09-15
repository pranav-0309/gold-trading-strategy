/**
 * HeroPrice — the Live view masthead: large serif bid/ask, mono spread, 24h
 * change badge derived from the H4 series, and the session-clock chip cluster.
 */
import { ArrowDownRight, ArrowUpRight, Minus } from 'lucide-react'
import type { Candle, TradingSession } from '@/api/contract'
import { cn } from '@/lib/utils'
import { CountUp } from '@/components/motion/CountUp'
import { SESSION_LABELS, fmtPrice } from '@/components/audit/format'

interface HeroPriceProps {
  bid: number
  ask: number
  spread: number
  /** H4 candles, oldest first — used for the 24h reference open. */
  h4Candles: Candle[]
  /** 'asian' | 'london' | 'newyork' | 'rollover' | null while the clock hydrates. */
  session: TradingSession | null
}

const SESSION_ORDER: readonly TradingSession[] = ['asian', 'london', 'newyork'] as const

/** Close of the bar ~24h before the latest one, or the earliest bar's open. */
function referenceOpen(candles: Candle[]): number | null {
  if (candles.length === 0) return null
  const latest = candles[candles.length - 1]
  const target = latest.time - 86_400
  let ref = candles[0].open
  for (const c of candles) {
    if (c.time <= target) ref = c.open
    else break
  }
  return Number.isFinite(ref) ? ref : null
}

export function HeroPrice({ bid, ask, spread, h4Candles, session }: HeroPriceProps) {
  const current = bid
  const open = referenceOpen(h4Candles)
  const hasChange =
    open != null && open > 0 && Number.isFinite(current) && current > 0
  const changeAbs = hasChange ? current - open : 0
  const changePct = hasChange ? (changeAbs / open) * 100 : 0
  const flat = Math.abs(changeAbs) < 0.005
  const ChangeIcon = flat ? Minus : changeAbs > 0 ? ArrowUpRight : ArrowDownRight
  const changeTone = flat
    ? 'text-muted-foreground'
    : changeAbs > 0
      ? 'text-profit'
      : 'text-loss'

  const ready = bid > 0

  return (
    <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
      <div className="flex flex-wrap items-end gap-x-8 gap-y-3">
        {/* Bid */}
        <div className="flex flex-col gap-1">
          <span className="font-mono text-[10px] tracking-widest text-muted-foreground uppercase">
            Bid
          </span>
          {ready ? (
            <CountUp
              value={bid}
              formatter={fmtPrice}
              className="font-serif text-4xl leading-none tracking-tight text-foreground md:text-5xl"
            />
          ) : (
            <span className="font-serif text-4xl leading-none text-muted-foreground/40 md:text-5xl">
              ——.——
            </span>
          )}
        </div>

        {/* Ask */}
        <div className="flex flex-col gap-1">
          <span className="font-mono text-[10px] tracking-widest text-muted-foreground uppercase">
            Ask
          </span>
          {ready ? (
            <CountUp
              value={ask}
              formatter={fmtPrice}
              className="font-serif text-4xl leading-none tracking-tight text-foreground md:text-5xl"
            />
          ) : (
            <span className="font-serif text-4xl leading-none text-muted-foreground/40 md:text-5xl">
              ——.——
            </span>
          )}
        </div>

        {/* Spread + 24h change */}
        <div className="flex flex-col gap-2 pb-1">
          <div className="flex items-baseline gap-1.5">
            <span className="font-mono text-[10px] tracking-widest text-muted-foreground uppercase">
              Spread
            </span>
            {ready ? (
              <CountUp
                value={spread}
                formatter={(v) => `${v.toFixed(2)}`}
                className="font-mono text-xs text-foreground"
              />
            ) : (
              <span className="font-mono text-xs text-muted-foreground/40">—</span>
            )}
          </div>
          {hasChange ? (
            <span
              className={cn(
                'inline-flex h-5 w-fit items-center gap-1 rounded-full border border-border px-2 font-mono text-[11px]',
                changeTone,
              )}
            >
              <ChangeIcon strokeWidth={1.5} className="size-3" />
              {changeAbs > 0 ? '+' : changeAbs < 0 ? '\u2212' : ''}
              {Math.abs(changeAbs).toFixed(2)} ({Math.abs(changePct).toFixed(2)}%)
              <span className="text-muted-foreground">24h</span>
            </span>
          ) : (
            <span className="inline-flex h-5 w-fit items-center rounded-full border border-border px-2 font-mono text-[11px] text-muted-foreground">
              24h ———
            </span>
          )}
        </div>
      </div>

      {/* Session chip cluster */}
      <div className="flex items-center gap-1.5">
        {SESSION_ORDER.map((s) => {
          const active = session === s
          return (
            <span
              key={s}
              className={cn(
                'inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono text-[10px]',
                active
                  ? 'border-foreground/25 bg-accent text-foreground'
                  : 'border-border text-muted-foreground',
              )}
            >
              <span
                className={cn(
                  'size-1.5 rounded-full',
                  active ? 'bg-foreground' : 'bg-foreground/20',
                )}
              />
              {SESSION_LABELS[s]}
            </span>
          )
        })}
        {session === 'rollover' ? (
          <span className="inline-flex items-center gap-1.5 rounded-full border border-border px-2 py-0.5 font-mono text-[10px] text-muted-foreground">
            <span className="size-1.5 rounded-full bg-foreground/20" />
            {SESSION_LABELS.rollover}
          </span>
        ) : null}
      </div>
    </div>
  )
}
