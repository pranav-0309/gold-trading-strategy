/**
 * RunsTab — chronological log of every agent run (traded or not), newest
 * first. Outcome filter is server-side (pushed to the audit store
 * debounced); setup-description search stays client-side over the fetched
 * server list.
 */
import { useEffect, useMemo, useState } from 'react'
import { Inbox, Search } from 'lucide-react'
import type { AgentRun, AgentRunFilter } from '@/api/contract'
import { useAuditStore } from '@/store/audit'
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
import { BiasBadge, EmptyState, ResultCount, RunOutcomeBadge, TableSkeleton } from './bits'
import { fmtDateTime, fmtMs, runLatencyMs, runModels } from './format'

interface RunsTabProps {
  runs: AgentRun[]
  loading: boolean
  onSelect: (run: AgentRun) => void
}

const ALL = 'all'

export function RunsTab({ runs, loading, onSelect }: RunsTabProps) {
  const [query, setQuery] = useState('')
  const [outcome, setOutcome] = useState(ALL)
  const setRunFilter = useAuditStore((s) => s.setRunFilter)

  // Server-side filter (debounced): outcome only — clear/empty omits the
  // param so the server returns all outcomes. Text search stays client-side.
  useEffect(() => {
    const filter: AgentRunFilter = {}
    if (outcome !== ALL) filter.outcome = outcome as AgentRun['outcome']
    const id = setTimeout(() => {
      void setRunFilter(filter)
    }, 350)
    return () => clearTimeout(id)
  }, [outcome, setRunFilter])

  // Client-side: text search over the fetched server list only.
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return runs.filter((r) => {
      if (q && !r.setup.description.toLowerCase().includes(q)) return false
      return true
    })
  }, [runs, query])

  return (
    <div className="flex flex-col gap-3">
      {/* Filters row */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-52 flex-1">
          <Search
            strokeWidth={1.5}
            className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
          />
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search setup description…"
            className="pl-8"
            aria-label="Search agent runs"
          />
        </div>
        <Select value={outcome} onValueChange={setOutcome}>
          <SelectTrigger size="sm" aria-label="Filter by outcome" className="w-36">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All outcomes</SelectItem>
            <SelectItem value="trade">Trade placed</SelectItem>
            <SelectItem value="pass">Passed</SelectItem>
            <SelectItem value="veto">Vetoed</SelectItem>
          </SelectContent>
        </Select>
      </div>

      {loading ? (
        <TableSkeleton rows={8} />
      ) : (
        <StaggerIn className="rounded-lg border" stagger={0.015}>
          <ResultCount count={filtered.length} label={filtered.length === 1 ? 'run' : 'runs'} />
          {filtered.length === 0 ? (
            <EmptyState icon={Inbox} title="No agent runs match the filters" />
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Triggered</TableHead>
                  <TableHead>Setup</TableHead>
                  <TableHead>Bias</TableHead>
                  <TableHead>Outcome</TableHead>
                  <TableHead>Models</TableHead>
                  <TableHead className="text-right">Latency</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filtered.map((r) => (
                  <TableRow
                    key={r.id}
                    role="button"
                    tabIndex={0}
                    aria-label={`Open agent run — ${r.setup.description} (${fmtDateTime(r.triggeredAt)})`}
                    onClick={() => onSelect(r)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        onSelect(r)
                      }
                    }}
                    className="cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
                  >
                    <TableCell className="font-numeric font-mono text-xs text-muted-foreground">
                      {fmtDateTime(r.triggeredAt)}
                    </TableCell>
                    <TableCell className="max-w-72 truncate" title={r.setup.description}>
                      <span className="text-xs">{r.setup.description}</span>
                      <span className="ml-1.5 font-mono text-[10px] text-muted-foreground">
                        {r.setup.timeframe}
                      </span>
                    </TableCell>
                    <TableCell>
                      <BiasBadge bias={r.setup.bias} />
                    </TableCell>
                    <TableCell>
                      <RunOutcomeBadge outcome={r.outcome} />
                    </TableCell>
                    <TableCell>
                      <div className="flex max-w-64 flex-col gap-0.5 truncate">
                        {runModels(r).map((m) => (
                          <span
                            key={m}
                            className="truncate font-mono text-[10px] text-muted-foreground"
                          >
                            {m}
                          </span>
                        ))}
                      </div>
                    </TableCell>
                    <TableCell className="text-right font-numeric font-mono text-xs text-muted-foreground">
                      {fmtMs(runLatencyMs(r))}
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
