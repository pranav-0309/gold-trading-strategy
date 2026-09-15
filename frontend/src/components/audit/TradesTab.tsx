/**
 * TradesTab — searchable + filterable table of closed trades.
 * All filtering/sorting is client-side over the parent-cached trade list.
 */
import { useMemo, useState } from 'react'
import { ChevronDown, ChevronUp, Inbox, Search } from 'lucide-react'
import type { Trade, TradingSession } from '@/api/contract'
import { cn } from '@/lib/utils'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { StaggerIn } from './StaggerIn'
import { DirectionBadge, EmptyState, OutcomeBadge, ResultCount, TableSkeleton } from './bits'
import { SESSION_LABELS, fmtDateTime, fmtDuration, fmtPrice, fmtUsd } from './format'

type SortKey = 'pnl' | 'openedAt'
type SortDir = 'asc' | 'desc'

interface TradesTabProps {
  trades: Trade[]
  loading: boolean
  onSelect: (trade: Trade) => void
}

const ALL = 'all'

const SESSION_ITEMS: TradingSession[] = ['asian', 'london', 'newyork', 'rollover']

function FilterSelect({
  value,
  onChange,
  items,
  ariaLabel,
}: {
  value: string
  onChange: (v: string) => void
  items: { value: string; label: string }[]
  ariaLabel: string
}) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger size="sm" aria-label={ariaLabel} className="w-32">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {items.map((item) => (
          <SelectItem key={item.value} value={item.value}>
            {item.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

/** yyyy-mm-dd -> UTC epoch ms; '' -> null. */
function dateInputToMs(v: string): number | null {
  if (!v) return null
  const ms = Date.parse(`${v}T00:00:00Z`)
  return Number.isNaN(ms) ? null : ms
}

function SortIcon({
  sortKey,
  sort,
}: {
  sortKey: SortKey
  sort: { key: SortKey; dir: SortDir } | null
}) {
  const active = sort?.key === sortKey
  const Icon = !active ? ChevronDown : sort.dir === 'asc' ? ChevronUp : ChevronDown
  return (
    <Icon
      strokeWidth={1.5}
      className={cn('size-3.5 transition-opacity', active ? 'opacity-100' : 'opacity-30')}
    />
  )
}

export function TradesTab({ trades, loading, onSelect }: TradesTabProps) {
  const [query, setQuery] = useState('')
  const [direction, setDirection] = useState(ALL)
  const [outcome, setOutcome] = useState(ALL)
  const [session, setSession] = useState(ALL)
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [sort, setSort] = useState<{ key: SortKey; dir: SortDir } | null>(null)

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    const fromMs = dateInputToMs(dateFrom)
    const toMs = dateInputToMs(dateTo) // inclusive: allow whole end day
    const toEnd = toMs != null ? toMs + 86_400_000 - 1 : null

    const rows = trades.filter((t) => {
      if (direction !== ALL && t.direction !== direction) return false
      if (outcome !== ALL && t.outcome !== outcome) return false
      if (session !== ALL && t.session !== session) return false
      if (fromMs != null && t.openedAt < fromMs) return false
      if (toEnd != null && t.openedAt > toEnd) return false
      if (q) {
        const haystack =
          `${t.id} ${t.direction} ${t.session} ${SESSION_LABELS[t.session]} ${fmtDateTime(t.openedAt)}`.toLowerCase()
        if (!haystack.includes(q)) return false
      }
      return true
    })

    if (sort) {
      const { key, dir } = sort
      rows.sort((a, b) => {
        const d = key === 'pnl' ? a.pnl - b.pnl : a.openedAt - b.openedAt
        return dir === 'asc' ? d : -d
      })
    }
    return rows
  }, [trades, query, direction, outcome, session, dateFrom, dateTo, sort])

  const toggleSort = (key: SortKey) => {
    setSort((prev) => {
      if (!prev || prev.key !== key) return { key, dir: 'desc' }
      if (prev.dir === 'desc') return { key, dir: 'asc' }
      return null
    })
  }

  return (
    <div className="flex flex-col gap-3">
      {/* Search + filters row */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-52 flex-1">
          <Search
            strokeWidth={1.5}
            className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
          />
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search id, direction, session, date…"
            className="pl-8"
            aria-label="Search trades"
          />
        </div>
        <FilterSelect
          ariaLabel="Filter by direction"
          value={direction}
          onChange={setDirection}
          items={[
            { value: ALL, label: 'All directions' },
            { value: 'long', label: 'Long' },
            { value: 'short', label: 'Short' },
          ]}
        />
        <FilterSelect
          ariaLabel="Filter by outcome"
          value={outcome}
          onChange={setOutcome}
          items={[
            { value: ALL, label: 'All outcomes' },
            { value: 'win', label: 'Win' },
            { value: 'loss', label: 'Loss' },
            { value: 'breakeven', label: 'Breakeven' },
          ]}
        />
        <FilterSelect
          ariaLabel="Filter by session"
          value={session}
          onChange={setSession}
          items={[
            { value: ALL, label: 'All sessions' },
            ...SESSION_ITEMS.map((s) => ({ value: s, label: SESSION_LABELS[s] })),
          ]}
        />
        <div className="flex items-center gap-1.5">
          <Input
            type="date"
            value={dateFrom}
            onChange={(e) => setDateFrom(e.target.value)}
            aria-label="From date"
            className="w-36"
          />
          <span className="text-xs text-muted-foreground">→</span>
          <Input
            type="date"
            value={dateTo}
            onChange={(e) => setDateTo(e.target.value)}
            aria-label="To date"
            className="w-36"
          />
        </div>
      </div>

      {loading ? (
        <TableSkeleton rows={8} />
      ) : (
        <StaggerIn className="rounded-lg border" stagger={0.015}>
          <ResultCount count={filtered.length} label={filtered.length === 1 ? 'trade' : 'trades'} />
          {filtered.length === 0 ? (
            <EmptyState icon={Inbox} title="No trades match the filters" />
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>
                    <button
                      type="button"
                      onClick={() => toggleSort('openedAt')}
                      className="flex items-center gap-1 text-xs hover:text-foreground"
                    >
                      Opened <SortIcon sortKey="openedAt" sort={sort} />
                    </button>
                  </TableHead>
                  <TableHead>Direction</TableHead>
                  <TableHead className="text-right">Lots</TableHead>
                  <TableHead className="text-right">Entry / Exit</TableHead>
                  <TableHead className="text-right">
                    <button
                      type="button"
                      onClick={() => toggleSort('pnl')}
                      className="flex items-center gap-1 text-xs hover:text-foreground"
                    >
                      P&amp;L <SortIcon sortKey="pnl" sort={sort} />
                    </button>
                  </TableHead>
                  <TableHead className="text-right">R</TableHead>
                  <TableHead>Outcome</TableHead>
                  <TableHead>Session</TableHead>
                  <TableHead className="text-right">Duration</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filtered.map((t) => (
                  <TableRow
                    key={t.id}
                    role="button"
                    tabIndex={0}
                    aria-label={`Open trade ${t.id} — ${t.direction} ${t.session} ${fmtDateTime(t.openedAt)}`}
                    onClick={() => onSelect(t)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        onSelect(t)
                      }
                    }}
                    className="cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
                  >
                    <TableCell className="font-numeric font-mono text-xs text-muted-foreground">
                      {fmtDateTime(t.openedAt)}
                    </TableCell>
                    <TableCell>
                      <DirectionBadge direction={t.direction} />
                    </TableCell>
                    <TableCell className="text-right font-numeric font-mono text-xs">
                      {t.lots.toFixed(2)}
                    </TableCell>
                    <TableCell className="text-right font-numeric font-mono text-xs">
                      {fmtPrice(t.entry)} / {fmtPrice(t.exit)}
                    </TableCell>
                    <TableCell
                      className={cn(
                        'text-right font-numeric font-mono text-xs',
                        t.pnl > 0
                          ? 'text-profit'
                          : t.pnl < 0
                            ? 'text-loss'
                            : 'text-muted-foreground',
                      )}
                    >
                      {fmtUsd(t.pnl)}
                    </TableCell>
                    <TableCell
                      className={cn(
                        'text-right font-numeric font-mono text-xs',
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
                    <TableCell className="text-xs text-muted-foreground">
                      {SESSION_LABELS[t.session]}
                    </TableCell>
                    <TableCell className="text-right font-numeric font-mono text-xs text-muted-foreground">
                      {fmtDuration(t.openedAt, t.closedAt)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </StaggerIn>
      )}
    </div>
  )
}
