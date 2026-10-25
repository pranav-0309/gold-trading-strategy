/**
 * PositionsTable — live open-position blotter. P&L and holding period tick with
 * the stream; the row set itself is owned by the market store.
 */
import { useEffect, useState } from 'react'
import { Briefcase } from 'lucide-react'
import type { Position } from '@/api/contract'
import { cn } from '@/lib/utils'
import { CountUp } from '@/components/motion/CountUp'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { DirectionBadge, EmptyState, TableSkeleton } from '@/components/audit/bits'
import { fmtDuration, fmtPrice, fmtUsd, strategyLabel } from '@/components/audit/format'

interface PositionsTableProps {
  positions: Position[]
  /** True while the initial account/position hydration is pending. */
  loading: boolean
}

function Pnl({ position }: { position: Position }) {
  const tone =
    position.pnl > 0 ? 'text-profit' : position.pnl < 0 ? 'text-loss' : 'text-muted-foreground'
  const pct = Number.isFinite(position.pnlPct) ? position.pnlPct : 0
  return (
    <span className="flex flex-col items-end gap-0.5">
      <CountUp
        value={position.pnl}
        formatter={fmtUsd}
        className={cn('font-mono text-xs', tone)}
      />
      <span className="font-mono text-[10px] text-muted-foreground">
        {pct > 0 ? '+' : pct < 0 ? '\u2212' : ''}
        {Math.abs(pct).toFixed(2)}%
      </span>
    </span>
  )
}

export function PositionsTable({ positions, loading }: PositionsTableProps) {
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (positions.length === 0) return
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [positions.length])

  return (
    <Card data-view-card className="gap-3">
      <CardHeader className="pb-0">
        <CardTitle className="flex items-center gap-2 font-serif text-base">
          <Briefcase strokeWidth={1.5} className="size-4 text-muted-foreground" />
          Open positions
          <span className="font-mono text-xs font-normal text-muted-foreground">
            {positions.length}
          </span>
        </CardTitle>
      </CardHeader>
      <CardContent className="px-0">
        {loading && positions.length === 0 ? (
          <TableSkeleton rows={3} />
        ) : positions.length === 0 ? (
          <EmptyState icon={Briefcase} title="No open positions" hint="Flat — no strategy is holding a position" />
        ) : (
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="text-[10px] tracking-wide uppercase">Direction</TableHead>
                <TableHead className="text-right text-[10px] tracking-wide uppercase">Lots</TableHead>
                <TableHead className="text-right text-[10px] tracking-wide uppercase">Entry</TableHead>
                <TableHead className="text-right text-[10px] tracking-wide uppercase">SL</TableHead>
                <TableHead className="text-right text-[10px] tracking-wide uppercase">TP</TableHead>
                <TableHead className="text-right text-[10px] tracking-wide uppercase">P&amp;L</TableHead>
                <TableHead className="text-right text-[10px] tracking-wide uppercase">Open for</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {positions.map((p) => (
                <TableRow key={p.id}>
                  <TableCell>
                    <DirectionBadge direction={p.direction} />
                    <span className="mt-1 block text-[10px] text-muted-foreground">
                      {strategyLabel(p.method)}
                    </span>
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs">
                    {p.lots.toFixed(2)}
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs text-muted-foreground">
                    {fmtPrice(p.entry)}
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs text-muted-foreground">
                    {fmtPrice(p.sl)}
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs text-muted-foreground">
                    {fmtPrice(p.tp)}
                  </TableCell>
                  <TableCell className="text-right">
                    <Pnl position={p} />
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs text-muted-foreground">
                    {fmtDuration(p.openedAt, now)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  )
}
