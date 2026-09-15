/**
 * ForecastChart — TimesFM-style forecast fan around a trade's entry.
 *
 * Local monochrome recharts composition: solid history line into the entry,
 * dashed point forecast toward the exit, shaded quantile band widening with
 * horizon. Strictly grayscale; the entry/SL/TP reference lines stay neutral
 * (semantic colors are reserved for P&L text in the summary block).
 */
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import type { TooltipContentProps } from 'recharts'
import type { Trade } from '@/api/contract'
import { buildForecastSeries } from './format'

interface ForecastChartProps {
  trade: Trade
  height?: number
}

type ChartTooltipProps = TooltipContentProps

export function ForecastChart({ trade, height = 180 }: ForecastChartProps) {
  const data = buildForecastSeries(trade)

  const tooltip = ({ active, label, payload }: ChartTooltipProps) => {
    if (!active || !payload?.length) return null
    const point = payload[0]?.value
    const text =
      typeof point === 'number' ? point.toFixed(2) : point != null ? String(point) : ''
    return (
      <div className="rounded-lg border bg-popover px-2.5 py-1.5 text-xs shadow-sm">
        <p className="font-mono text-[10px] text-muted-foreground">{label}</p>
        <p className="font-mono font-numeric text-foreground">{text}</p>
      </div>
    )
  }

  return (
    <div className="w-full" style={{ height }}>
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="currentColor" className="text-foreground/10" vertical={false} />
          <XAxis
            dataKey="label"
            tickLine={false}
            axisLine={{ stroke: 'currentColor', className: 'text-foreground/20' }}
            tick={{ fill: 'currentColor', className: 'text-foreground/60', fontSize: 10, fontFamily: 'var(--font-mono)' }}
            tickMargin={6}
          />
          <YAxis
            domain={['dataMin - 2', 'dataMax + 2']}
            width={44}
            tickLine={false}
            axisLine={false}
            tick={{ fill: 'currentColor', className: 'text-foreground/60', fontSize: 10, fontFamily: 'var(--font-mono)' }}
            tickFormatter={(v: number) => v.toFixed(1)}
          />
          <Tooltip
            content={tooltip}
            cursor={{ stroke: 'currentColor', strokeDasharray: '2 2', className: 'text-foreground/30' }}
          />
          {/* Quantile band: stacked on `lo` so the top edge = lo + band */}
          <Area
            dataKey="band"
            stackId="band"
            stroke="none"
            fill="currentColor"
            className="text-foreground/10"
            isAnimationActive={false}
            connectNulls={false}
          />
          <Area dataKey="lo" stackId="band" stroke="none" fill="none" isAnimationActive={false} />
          {/* Point path (used for band geometry reference; invisible line */}
          {/* is avoided by using forecast/history split lines below) */}
          <Line
            type="monotone"
            dataKey="history"
            stroke="currentColor"
            className="text-foreground"
            strokeWidth={1.5}
            dot={false}
            connectNulls={false}
            isAnimationActive={false}
          />
          <Line
            type="monotone"
            dataKey="forecast"
            stroke="currentColor"
            className="text-foreground"
            strokeWidth={1.5}
            strokeDasharray="4 3"
            dot={{ r: 2, fill: 'currentColor', className: 'text-foreground' }}
            connectNulls={false}
            isAnimationActive={false}
          />
          <ReferenceLine
            x="entry"
            stroke="currentColor"
            className="text-foreground/30"
            strokeDasharray="2 2"
            label={{
              value: 'entry',
              position: 'insideTopLeft',
              fill: 'currentColor',
              fontSize: 9,
              fontFamily: 'var(--font-mono)',
            }}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  )
}