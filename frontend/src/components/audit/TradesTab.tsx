/**
 * TradesTab — searchable + filterable table of closed trades.
 * Direction/outcome/session/closedAt-window filters are server-side (pushed
 * to the audit store debounced, over the `from`/`to` closedAt window);
 * text search + sorting stay client-side over the fetched server list.
 */
import { useEffect, useMemo, useState } from 'react'
import { ChevronDown, ChevronUp, Inbox, Search } from 'lucide-react'
import type { Trade, TradeFilter, TradingSession } from '@/api/contract'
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
import { SESSION_LABELS, fmtDateTime, fmtDuration, fmtPrice, fmtUsd, strategyLabel } from './format'
import { useAuditStore } from '@/store/audit'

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
  const setTradeFilter = useAuditStore((s) => s.setTradeFilter)

  // Server-side filters (debounced): direction/outcome/session plus the
  // closedAt window — the server `from`/`to` bounds closedAt, so the date
  // inputs select closed trades ("Closed from/to"), not opened ones.
  useEffect(() => {
    const fromMs = dateInputToMs(dateFrom)
    const toMs = dateInputToMs(dateTo) // inclusive: allow whole end day
    const toEnd = toMs != null ? toMs + 86_400_000 - 1 : null
    const filter: TradeFilter = {}
    if (direction !== ALL) filter.direction = direction as Trade['direction']
    if (outcome !== ALL) filter.outcome = outcome as Trade['outcome']
    if (session !== ALL) filter.session = session as TradingSession
    if (fromMs != null) filter.from = fromMs
    if (toEnd != null) filter.to = toEnd
    const id = setTimeout(() => {
      void setTradeFilter(filter)
    }, 350)
    return () => clearTimeout(id)
  }, [direction, outcome, session, dateFrom, dateTo, setTradeFilter])

  // Client-side: text search + sort over the fetched server list only.
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()

    const rows = trades.filter((t) => {
      if (q) {
        const haystack =
          `${t.id} ${t.direction} ${t.session} ${SESSION_LABELS[t.session]} ${strategyLabel(t.method)} ${t.closeReason ?? ''} ${fmtDateTime(t.openedAt)} ${fmtDateTime(t.closedAt)}`.toLowerCase()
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
  }, [trades, query, sort])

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
          <span className="text-xs text-muted-foreground">Closed</span>
          <Input
            type="date"
            value={dateFrom}
            onChange={(e) => setDateFrom(e.target.value)}
            aria-label="Closed from date"
            title="Closed from date"
            className="w-36"
          />
          <span className="text-xs text-muted-foreground">→</span>
          <Input
            type="date"
            value={dateTo}
            onChange={(e) => setDateTo(e.target.value)}
            aria-label="Closed to date"
            title="Closed to date"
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
                  <TableHead>Strategy</TableHead>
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
                  <TableHead>Close reason</TableHead>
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
                    <TableCell className="text-xs text-muted-foreground">
                      {strategyLabel(t.method)}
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
                      title={
                        t.rMultiple === 0 && t.mfe === 0 && t.mae === 0
                          ? 'The live loop does not compute R multiples — showing n/a instead of a fabricated zero'
                          : undefined
                      }
                      className={cn(
                        'text-right font-numeric font-mono text-xs',
                        t.rMultiple === 0 && t.mfe === 0 && t.mae === 0
                          ? 'text-muted-foreground'
                          : t.rMultiple > 0.05
                            ? 'text-profit'
                            : t.rMultiple < -0.05
                              ? 'text-loss'
                              : 'text-muted-foreground',
                      )}
                    >
                      {t.rMultiple === 0 && t.mfe === 0 && t.mae === 0 ? (
                        'n/a (live)'
                      ) : (
                        <>
                          {t.rMultiple > 0 ? '+' : t.rMultiple < 0 ? '\u2212' : ''}
                          {Math.abs(t.rMultiple).toFixed(2)}
                        </>
                      )}
                    </TableCell>
                    <TableCell>
                      <OutcomeBadge outcome={t.outcome} />
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {SESSION_LABELS[t.session]}
                    </TableCell>
                    <TableCell
                      className="max-w-40 truncate text-xs text-muted-foreground"
                      title={t.closeReason ?? undefined}
                    >
                      {t.closeReason ?? '—'}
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
