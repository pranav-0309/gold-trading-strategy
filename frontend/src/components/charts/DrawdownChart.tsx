import { useMemo } from 'react'
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import type { TooltipContentProps } from 'recharts'
import type { EquityPoint } from '@/api/contract'
import { fmtDate } from '@/components/audit/format'
import { prefersReducedMotion } from '@/lib/gsap'
import { BT_AXIS_WIDTH } from './EquityChart'

export interface DrawdownChartProps {
  data: EquityPoint[]
  /** Shared [min, max] second domain from the equity curve. */
  xDomain?: [number, number]
  height?: number
}

type ChartTooltipProps = TooltipContentProps

export function DrawdownChart({ data, xDomain, height = 130 }: DrawdownChartProps) {
  const ready = data.length >= 2

  // Rendered as a negative, inverted area: depth hangs below the zero line.
  const series = useMemo(
    () => data.map((p) => ({ t: p.t, depth: -Math.abs(p.drawdownPct) })),
    [data],
  )

  const domain = useMemo<[number, number] | null>(() => {
    if (xDomain) return xDomain
    if (data.length < 2) return null
    const first = data[0].t
    const last = data[data.length - 1].t
    return first === last ? [first - 1, last + 1] : [first, last]
  }, [data, xDomain])

  const floor = useMemo(() => {
    let min = 0
    for (const p of series) if (p.depth < min) min = p.depth
    // Round the floor up to a tidy tick boundary so the axis reads cleanly.
    const magnitude = Math.max(0.5, Math.ceil(Math.abs(min) * 2) / 2)
    return -magnitude
  }, [series])

  if (!ready || domain == null) {
    return (
      <div
        className="flex items-center justify-center text-xs text-muted-foreground"
        style={{ height }}
      >
        No drawdown data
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
        <p className="font-mono font-numeric text-loss">
          {typeof value === 'number' ? `\u2212${Math.abs(value).toFixed(2)}%` : '\u2014'}
        </p>
      </div>
    )
  }

  return (
    <div className="w-full" style={{ height }}>
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart data={series} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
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
            dataKey="depth"
            type="number"
            domain={[floor, 0]}
            width={BT_AXIS_WIDTH}
            tickLine={false}
            axisLine={false}
            tick={{
              fill: 'currentColor',
              className: 'text-foreground/60',
              fontSize: 10,
              fontFamily: 'var(--font-mono)',
            }}
            tickFormatter={(v: number) => `${Math.abs(v).toFixed(1)}%`}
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
            dataKey="depth"
            name="Drawdown"
            stroke="currentColor"
            className="text-loss"
            strokeWidth={1.5}
            fill="currentColor"
            fillOpacity={0.12}
            dot={false}
            activeDot={{ r: 2.5, fill: 'currentColor', className: 'text-loss', stroke: 'none' }}
            isAnimationActive={!prefersReducedMotion()}
            animationDuration={700}
            animationEasing="ease-out"
          />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  )
}
