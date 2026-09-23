/**
 * CostsTab — AI cost audit: summary cards, group-by breakdown, and the
 * per-call ledger (GET /api/ai-costs + /api/ai-costs/summary via the costs
 * store). Run id / agent / model filter server-side through the store
 * (debounced, newest 200 rows per filter window); text search / source
 * filter stay client-side over the fetched server list; the group-by
 * dimension refetches the summary server-side.
 *
 * Null costs render as "—", never NaN. Server values (run id, agent, model)
 * render as JSX text only — never raw HTML.
 */
import { useEffect, useMemo, useState } from 'react'
import { CircleDollarSign, Inbox, Search } from 'lucide-react'
import { AGENT_NAMES, type CostFilter, type LlmUsage } from '@/api/contract'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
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
import { EmptyState, ErrorState, ResultCount, TableSkeleton } from './bits'
import { fmtDateTime, fmtUsdPlain } from './format'
import { COST_GROUP_BYS, useCostsStore, type CostGroupBy } from '@/store/costs'
import { useCreditsStore } from '@/store/credits'

const ALL = 'all'

/** Actual USD or "—" when the gateway cost is missing. Never NaN. */
export function fmtCostUsd(costUsd: number | null | undefined): string {
  return typeof costUsd === 'number' && Number.isFinite(costUsd) ? fmtUsdPlain(costUsd) : '—'
}

function shortRunId(runId: string): string {
  return runId.length > 8 ? runId.slice(0, 8) : runId
}

function isMissingCost(c: LlmUsage): boolean {
  return c.costUsd == null || c.costSource === 'missing'
}

function CostSourceBadge({ source }: { source: string }) {
  const gateway = source === 'gateway'
  return (
    <Badge
      variant="outline"
      className={cn(
        'text-[11px]',
        gateway ? 'text-profit border-profit/40' : 'text-muted-foreground',
      )}
    >
      {gateway ? 'gateway' : 'missing'}
    </Badge>
  )
}

function SummaryCards() {
  const summary = useCostsStore((s) => s.summary)
  const summaryLoading = useCostsStore((s) => s.summaryLoading)
  const costs = useCostsStore((s) => s.costs)
  const costsLoading = useCostsStore((s) => s.costsLoading)
  const credits = useCreditsStore((s) => s.credits)

  const missing = useMemo(() => costs.filter(isMissingCost).length, [costs])

  const cards: { label: string; value: string }[] =
    summaryLoading && summary == null
      ? []
      : [
          {
            label: 'AI credits left',
            value: credits != null ? fmtCostUsd(credits.balance) : '—',
          },
          {
            label: 'Total actual cost',
            value: summary != null ? fmtCostUsd(summary.costUsd) : '—',
          },
          {
            label: 'Total tokens',
            value:
              summary != null
                ? summary.totalTokens.toLocaleString('en-US')
                : '—',
          },
          {
            label: 'LLM calls',
            value:
              summary != null
                ? (summary.calls ?? summary.count).toLocaleString('en-US')
                : '—',
          },
          {
            label: 'Missing cost',
            value:
              costsLoading && costs.length === 0
                ? '—'
                : missing.toLocaleString('en-US'),
          },
        ]

  if (cards.length === 0) {
    return <TableSkeleton rows={1} />
  }

  return (
    <div className="grid grid-cols-2 gap-2 lg:grid-cols-5">
      {cards.map((c) => (
        <Card key={c.label}>
          <CardHeader className="pb-1">
            <CardTitle className="text-xs font-normal text-muted-foreground">
              {c.label}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="font-numeric font-mono text-lg">{c.value}</p>
          </CardContent>
        </Card>
      ))}
    </div>
  )
}

function Breakdown() {
  const summary = useCostsStore((s) => s.summary)
  const summaryLoading = useCostsStore((s) => s.summaryLoading)
  const summaryError = useCostsStore((s) => s.summaryError)
  const retrySummary = useCostsStore((s) => s.retrySummary)
  const groupBy = useCostsStore((s) => s.groupBy)
  const setGroupBy = useCostsStore((s) => s.setGroupBy)

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-2">
        <h2 className="text-sm font-medium">Breakdown</h2>
        <Select
          value={groupBy}
          onValueChange={(v) => void setGroupBy(v as CostGroupBy)}
        >
          <SelectTrigger size="sm" aria-label="Group breakdown by" className="w-32">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {COST_GROUP_BYS.map((g) => (
              <SelectItem key={g} value={g}>
                By {g}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {summaryError ? (
        <ErrorState label="cost summary" onRetry={() => void retrySummary()} />
      ) : summaryLoading && summary == null ? (
        <TableSkeleton rows={4} />
      ) : (summary?.groups.length ?? 0) === 0 ? (
        <EmptyState
          icon={Inbox}
          title="No cost data yet"
          hint="Aggregates appear here once the pipeline logs LLM usage."
        />
      ) : (
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead>{groupBy}</TableHead>
                <TableHead className="text-right">Calls</TableHead>
                <TableHead className="text-right">Prompt</TableHead>
                <TableHead className="text-right">Completion</TableHead>
                <TableHead className="text-right">Total tokens</TableHead>
                <TableHead className="text-right">Actual cost</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(summary?.groups ?? []).map((g) => (
                <TableRow key={g.key} className="hover:bg-transparent">
                  <TableCell className="max-w-48 truncate font-mono text-xs" title={g.key}>
                    {g.key}
                  </TableCell>
                  <TableCell className="text-right font-numeric font-mono text-xs">
                    {g.calls.toLocaleString('en-US')}
                  </TableCell>
                  <TableCell className="text-right font-numeric font-mono text-xs text-muted-foreground">
                    {g.promptTokens.toLocaleString('en-US')}
                  </TableCell>
                  <TableCell className="text-right font-numeric font-mono text-xs text-muted-foreground">
                    {g.completionTokens.toLocaleString('en-US')}
                  </TableCell>
                  <TableCell className="text-right font-numeric font-mono text-xs">
                    {g.totalTokens.toLocaleString('en-US')}
                  </TableCell>
                  <TableCell className="text-right font-numeric font-mono text-xs">
                    {fmtCostUsd(g.costUsd)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  )
}

function Ledger() {
  const costs = useCostsStore((s) => s.costs)
  const costsLoading = useCostsStore((s) => s.costsLoading)
  const costsError = useCostsStore((s) => s.costsError)
  const retryCosts = useCostsStore((s) => s.retryCosts)
  const filter = useCostsStore((s) => s.filter)
  const setFilter = useCostsStore((s) => s.setFilter)

  // Server-side filters (debounced into the store): exact run id plus
  // agent / model. The client search below stays secondary over the
  // fetched server list.
  const [runId, setRunId] = useState(filter.runId ?? '')
  const [agent, setAgent] = useState(filter.agent ?? ALL)
  const [model, setModel] = useState(filter.model ?? ALL)

  useEffect(() => {
    const id = setTimeout(() => {
      const prev = useCostsStore.getState().filter
      const next: CostFilter = { ...prev }
      if (runId.trim()) next.runId = runId.trim()
      else delete next.runId
      if (agent !== ALL) next.agent = agent
      else delete next.agent
      if (model !== ALL) next.model = model
      else delete next.model
      void setFilter(next)
    }, 350)
    return () => clearTimeout(id)
  }, [runId, agent, model, setFilter])

  // Model options come from the fetched window plus the active filter, so
  // the select never blanks out a selection the window no longer contains.
  const modelOptions = useMemo(() => {
    const options = new Set(costs.map((c) => c.model))
    if (filter.model) options.add(filter.model)
    if (model !== ALL) options.add(model)
    return [...options].sort((a, b) => a.localeCompare(b))
  }, [costs, filter.model, model])

  const hasServerFilter = Boolean(filter.runId ?? filter.agent ?? filter.model)

  const [query, setQuery] = useState('')
  const [source, setSource] = useState(ALL)

  // Client-side: text search (agent / model / run id) + source filter over
  // the fetched server list only. Server order (newest-first) is preserved.
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return costs.filter((c) => {
      if (source !== ALL && c.costSource !== source) return false
      if (
        q &&
        !c.agent.toLowerCase().includes(q) &&
        !c.model.toLowerCase().includes(q) &&
        !c.runId.toLowerCase().includes(q)
      ) {
        return false
      }
      return true
    })
  }, [costs, query, source])

  if (costsError) {
    return <ErrorState label="AI costs" onRetry={() => void retryCosts()} />
  }

  if (costsLoading && costs.length === 0) {
    return <TableSkeleton rows={8} />
  }

  return (
    <div className="flex flex-col gap-3">
      {/* Server-side filter row (debounced into the store) */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-52 flex-1">
          <Search
            strokeWidth={1.5}
            className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
          />
          <Input
            value={runId}
            onChange={(e) => setRunId(e.target.value)}
            placeholder="Run ID (exact match, server filter)…"
            className="pl-8 font-mono text-xs"
            aria-label="Filter AI costs by run ID on the server"
          />
        </div>
        <Select value={agent} onValueChange={setAgent}>
          <SelectTrigger size="sm" aria-label="Filter by agent on the server" className="w-36">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All agents</SelectItem>
            {AGENT_NAMES.map((a) => (
              <SelectItem key={a} value={a}>
                {a}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={model} onValueChange={setModel}>
          <SelectTrigger size="sm" aria-label="Filter by model on the server" className="w-44">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All models</SelectItem>
            {modelOptions.map((m) => (
              <SelectItem key={m} value={m}>
                {m}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {/* Client-side search row (secondary, over the fetched server list) */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-52 flex-1">
          <Search
            strokeWidth={1.5}
            className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
          />
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search agent, model, run id…"
            className="pl-8"
            aria-label="Search AI cost ledger"
          />
        </div>
        <Select value={source} onValueChange={setSource}>
          <SelectTrigger size="sm" aria-label="Filter by cost source" className="w-36">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All sources</SelectItem>
            <SelectItem value="gateway">Gateway</SelectItem>
            <SelectItem value="missing">Missing</SelectItem>
          </SelectContent>
        </Select>
      </div>

      <StaggerIn className="rounded-lg border" stagger={0.015}>
        <ResultCount count={filtered.length} label={filtered.length === 1 ? 'call' : 'calls'} />
        {filtered.length === 0 ? (
          <EmptyState
            icon={costs.length === 0 ? CircleDollarSign : Inbox}
            title={
              costs.length === 0
                ? hasServerFilter
                  ? 'No calls match the server filters'
                  : 'No LLM calls logged yet'
                : 'No calls match the filters'
            }
            hint={
              costs.length === 0
                ? hasServerFilter
                  ? 'The server returns the newest 200 rows per filter window — clear or widen the run/agent/model filters.'
                  : 'Per-call usage appears here once the pipeline logs LLM calls (server window: newest 200 rows).'
                : undefined
            }
          />
        ) : (
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead>Time</TableHead>
                <TableHead>Run</TableHead>
                <TableHead>Agent</TableHead>
                <TableHead>Model</TableHead>
                <TableHead className="text-right">Tokens</TableHead>
                <TableHead className="text-right">Actual USD</TableHead>
                <TableHead>Source</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {filtered.map((c, i) => (
                <TableRow
                  key={c.id ?? c.generationId ?? `${c.runId}-${c.timestamp}-${i}`}
                  className="hover:bg-transparent"
                >
                  <TableCell className="font-numeric font-mono text-xs text-muted-foreground">
                    {fmtDateTime(c.timestamp)}
                  </TableCell>
                  <TableCell
                    className="font-mono text-xs text-muted-foreground"
                    title={c.runId}
                  >
                    {shortRunId(c.runId)}
                  </TableCell>
                  <TableCell className="font-mono text-xs">{c.agent}</TableCell>
                  <TableCell
                    className="max-w-48 truncate font-mono text-[11px] text-muted-foreground"
                    title={c.model}
                  >
                    {c.model}
                  </TableCell>
                  <TableCell
                    className="text-right font-numeric font-mono text-xs"
                    title={`prompt ${c.promptTokens.toLocaleString('en-US')} + completion ${c.completionTokens.toLocaleString('en-US')}`}
                  >
                    {c.totalTokens.toLocaleString('en-US')}
                  </TableCell>
                  <TableCell className="text-right font-numeric font-mono text-xs">
                    {fmtCostUsd(c.costUsd)}
                  </TableCell>
                  <TableCell>
                    <CostSourceBadge source={c.costSource} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </StaggerIn>
    </div>
  )
}

export function CostsTab() {
  return (
    <div className="flex flex-col gap-4">
      <SummaryCards />
      <Breakdown />
      <Ledger />
    </div>
  )
}
