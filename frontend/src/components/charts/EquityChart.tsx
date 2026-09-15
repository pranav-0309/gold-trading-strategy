import { useMemo } from 'react'
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import type { TooltipContentProps } from 'recharts'
import type { EquityPoint } from '@/api/contract'
import { fmtDate } from '@/components/audit/format'
import { prefersReducedMotion } from '@/lib/gsap'

interface EquityChartProps {
  data: EquityPoint[]
  /** Shared [min, max] second domain — supplied by the parent so the equity
   * and drawdown panels stay pixel-aligned. */
  xDomain?: [number, number]
  height?: number
}

type ChartTooltipProps = TooltipContentProps

export const BT_AXIS_WIDTH = 56

function fmtAxisUsd(v: number): string {
  return Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(1)}k` : v.toFixed(0)
}

/** [first, last] second domain of a curve, padded when degenerate. */
function curveDomain(data: EquityPoint[]): [number, number] {
  const first = data[0].t
  const last = data[data.length - 1].t
  return first === last ? [first - 1, last + 1] : [first, last]
}

export function EquityChart({ data, xDomain, height = 240 }: EquityChartProps) {
  const domain = useMemo<[number, number] | null>(() => {
    if (xDomain) return xDomain
    if (data.length < 2) return null
    return curveDomain(data)
  }, [data, xDomain])

  const yDomain = useMemo<[number, number] | null>(() => {
    if (data.length < 2) return null
    let lo = Infinity
    let hi = -Infinity
    for (const p of data) {
      if (p.equity < lo) lo = p.equity
      if (p.equity > hi) hi = p.equity
    }
    if (!Number.isFinite(lo) || !Number.isFinite(hi)) return null
    const pad = Math.max(1, (hi - lo) * 0.08)
    return [lo - pad, hi + pad]
  }, [data])

  if (domain == null || yDomain == null) {
    return (
      <div
        className="flex items-center justify-center text-xs text-muted-foreground"
        style={{ height }}
      >
        No equity data
      </div>
    )
  }

  const tooltip = ({ active, label, payload }: ChartTooltipProps) => {
    if (!active || !payload?.length) return null
    const value = payload[0]?.value
    return (
      <div className="rounded-lg border bg-popover px-2.5 py-1.5 text-xs shadow-sm">
        <p className="font-mono text-[10px] text-muted-foreground">
          {typeof label === 'number' ? fmtDate(label * 1000) : label}
        </p>
        <p className="font-mono font-numeric text-foreground">
          {typeof value === 'number'
            ? `$${value.toLocaleString('en-US', { maximumFractionDigits: 2 })}`
            : '\u2014'}
        </p>
      </div>
    )
  }

  return (
    <div className="w-full" style={{ height }}>
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="currentColor" className="text-foreground/10" vertical={false} />
          <XAxis
            dataKey="t"
            type="number"
            domain={domain}
            tickLine={false}
            axisLine={{ stroke: 'currentColor', className: 'text-foreground/20' }}
            tick={{
              fill: 'currentColor',
              className: 'text-foreground/60',
              fontSize: 10,
              fontFamily: 'var(--font-mono)',
            }}
            tickMargin={6}
            minTickGap={64}
            tickFormatter={(v: number) => fmtDate(v * 1000)}
          />
          <YAxis
            dataKey="equity"
            type="number"
            domain={yDomain}
            width={BT_AXIS_WIDTH}
            tickLine={false}
            axisLine={false}
            tick={{
              fill: 'currentColor',
              className: 'text-foreground/60',
              fontSize: 10,
              fontFamily: 'var(--font-mono)',
            }}
            tickFormatter={(v: number) => fmtAxisUsd(v)}
          />
          <Tooltip
            content={tooltip}
            cursor={{
              stroke: 'currentColor',
              strokeDasharray: '2 2',
              className: 'text-foreground/30',
            }}
          />
          <Area
            type="monotone"
            dataKey="equity"
            name="Equity"
            stroke="currentColor"
            className="text-foreground"
            strokeWidth={1.5}
            fill="currentColor"
            fillOpacity={0.08}
            dot={false}
            activeDot={{
              r: 2.5,
              fill: 'currentColor',
              className: 'text-foreground',
              stroke: 'none',
            }}
            isAnimationActive={!prefersReducedMotion()}
            animationDuration={700}
            animationEasing="ease-out"
          />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  )
}
