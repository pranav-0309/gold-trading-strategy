import { useMemo, useState } from 'react'
import { ChevronDown, ChevronUp, Inbox } from 'lucide-react'
import type { Trade } from '@/api/contract'
import { cn } from '@/lib/utils'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { DirectionBadge, EmptyState, OutcomeBadge } from '@/components/audit/bits'
import { SESSION_LABELS, fmtDateTime, fmtDuration, fmtPrice, fmtUsd } from '@/components/audit/format'

type SortKey = 'openedAt' | 'lots' | 'pnl' | 'rMultiple' | 'duration' | 'session'
type SortDir = 'asc' | 'desc'

interface TradeListProps {
  trades: Trade[]
}

interface SortState {
  key: SortKey
  dir: SortDir
}

function durationMin(t: Trade): number {
  return Math.max(1, Math.round((t.closedAt - t.openedAt) / 60_000))
}

function sortValue(t: Trade, key: SortKey): number | string {
  switch (key) {
    case 'lots':
      return t.lots
    case 'pnl':
      return t.pnl
    case 'rMultiple':
      return t.rMultiple
    case 'duration':
      return durationMin(t)
    case 'session':
      return t.session
    default:
      return t.openedAt
  }
}

function SortHead({
  label,
  sortKey,
  sort,
  onToggle,
  align,
}: {
  label: string
  sortKey: SortKey
  sort: SortState
  onToggle: (key: SortKey) => void
  align?: 'right'
}) {
  const active = sort.key === sortKey
  const Icon = !active || sort.dir === 'desc' ? ChevronDown : ChevronUp
  return (
    <TableHead className={align === 'right' ? 'text-right' : undefined}>
      <button
        type="button"
        onClick={() => onToggle(sortKey)}
        className={cn(
          'flex items-center gap-1 text-xs hover:text-foreground',
          align === 'right' && 'ml-auto',
        )}
      >
        {label}
        <Icon
          strokeWidth={1.5}
          className={cn('size-3.5', active ? 'opacity-100' : 'opacity-30')}
        />
      </button>
    </TableHead>
  )
}

export function TradeList({ trades }: TradeListProps) {
  const [sort, setSort] = useState<SortState>({ key: 'openedAt', dir: 'asc' })

  const sorted = useMemo(() => {
    const rows = [...trades]
    const { key, dir } = sort
    rows.sort((a, b) => {
      const va = sortValue(a, key)
      const vb = sortValue(b, key)
      const d = typeof va === 'string' || typeof vb === 'string'
        ? String(va).localeCompare(String(vb))
        : va - vb
      return dir === 'asc' ? d : -d
    })
    return rows
  }, [trades, sort])

  const toggleSort = (key: SortKey) => {
    setSort((prev) => {
      if (prev.key !== key) return { key, dir: 'desc' }
      return { key, dir: prev.dir === 'desc' ? 'asc' : 'desc' }
    })
  }

  return (
    <Card data-view-card>
      <CardHeader>
        <CardTitle className="font-serif">Trade ledger</CardTitle>
        <p className="text-xs text-muted-foreground">
          <span className="font-numeric text-foreground">{sorted.length}</span>{' '}
          {sorted.length === 1 ? 'trade' : 'trades'}
        </p>
      </CardHeader>
      <CardContent className="px-0">
        {sorted.length === 0 ? (
          <EmptyState icon={Inbox} title="No trades in this run" />
        ) : (
          <div className="max-h-[440px] overflow-y-auto">
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <SortHead label="Opened" sortKey="openedAt" sort={sort} onToggle={toggleSort} />
                  <TableHead>Direction</TableHead>
                  <SortHead
                    label="Lots"
                    sortKey="lots"
                    sort={sort}
                    onToggle={toggleSort}
                    align="right"
                  />
                  <TableHead className="text-right">Entry / Exit</TableHead>
                  <SortHead
                    label="P&L"
                    sortKey="pnl"
                    sort={sort}
                    onToggle={toggleSort}
                    align="right"
                  />
                  <SortHead
                    label="R"
                    sortKey="rMultiple"
                    sort={sort}
                    onToggle={toggleSort}
                    align="right"
                  />
                  <TableHead>Outcome</TableHead>
                  <SortHead label="Session" sortKey="session" sort={sort} onToggle={toggleSort} />
                  <SortHead
                    label="Duration"
                    sortKey="duration"
                    sort={sort}
                    onToggle={toggleSort}
                    align="right"
                  />
                </TableRow>
              </TableHeader>
              <TableBody>
                {sorted.map((t) => (
                  <TableRow key={t.id}>
                    <TableCell className="font-mono font-numeric text-xs text-muted-foreground">
                      {fmtDateTime(t.openedAt)}
                    </TableCell>
                    <TableCell>
                      <DirectionBadge direction={t.direction} />
                    </TableCell>
                    <TableCell className="text-right font-mono font-numeric text-xs">
                      {t.lots.toFixed(2)}
                    </TableCell>
                    <TableCell className="text-right font-mono font-numeric text-xs">
                      {fmtPrice(t.entry)} / {fmtPrice(t.exit)}
                    </TableCell>
                    <TableCell
                      className={cn(
                        'text-right font-mono font-numeric text-xs',
                        t.pnl > 0 ? 'text-profit' : t.pnl < 0 ? 'text-loss' : 'text-muted-foreground',
                      )}
                    >
                      {fmtUsd(t.pnl)}
                    </TableCell>
                    <TableCell
                      className={cn(
                        'text-right font-mono font-numeric text-xs',
                        t.rMultiple > 0.05
                          ? 'text-profit'
                          : t.rMultiple < -0.05
                            ? 'text-loss'
                            : 'text-muted-foreground',
                      )}
                    >
                      {t.rMultiple > 0 ? '+' : t.rMultiple < 0 ? '\u2212' : ''}
                      {Math.abs(t.rMultiple).toFixed(2)}
                    </TableCell>
                    <TableCell>
                      <OutcomeBadge outcome={t.outcome} />
                    </TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">
                      {SESSION_LABELS[t.session]}
                    </TableCell>
                    <TableCell className="text-right font-mono font-numeric text-xs text-muted-foreground">
                      {fmtDuration(t.openedAt, t.closedAt)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
