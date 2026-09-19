/**
 * Audit / History — "Every decision, every trade — fully traceable."
 *
 * Three tabs over the real REST transport (via the audit + costs stores):
 *  - Trades: closed trades newest-first (open legs excluded server-side),
 *    click → detail.
 *  - Agent Runs: every pipeline run (traded or not), click → detail.
 *  - AI Costs: per-call LLM usage ledger + cost summary (via the costs
 *    store), lazy-loaded on first selection — not on mount.
 *
 * Each panel loads, fails, and retries independently and names its surface.
 * The store holds the server-filtered lists, so an empty list here means
 * genuinely empty (no closed trades yet / no runs before the first setup) —
 * rendered with an honest empty state and a next action. Text search/sort
 * inside the tabs stays client-side over the fetched server list.
 */
import { useEffect, useMemo, useState } from 'react'
import type { AgentRun, Trade } from '@/api/contract'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Button } from '@/components/ui/button'
import { Inbox, ScrollText } from 'lucide-react'
import { TradesTab } from '@/components/audit/TradesTab'
import { RunsTab } from '@/components/audit/RunsTab'
import { CostsTab } from '@/components/audit/CostsTab'
import { DetailSheet, type AuditSelection } from '@/components/audit/DetailSheet'
import { EmptyState, ErrorState, SheetSkeleton } from '@/components/audit/bits'
import { makeEquityAtEntry } from '@/components/audit/format'
import { useAuditStore } from '@/store/audit'
import { useCostsStore } from '@/store/costs'

export default function AuditView() {
  const trades = useAuditStore((s) => s.trades)
  const runs = useAuditStore((s) => s.runs)
  const tradesLoading = useAuditStore((s) => s.tradesLoading)
  const runsLoading = useAuditStore((s) => s.runsLoading)
  const tradesError = useAuditStore((s) => s.tradesError)
  const runsError = useAuditStore((s) => s.runsError)
  const load = useAuditStore((s) => s.load)
  const retryTrades = useAuditStore((s) => s.retryTrades)
  const retryRuns = useAuditStore((s) => s.retryRuns)
  const loadCosts = useCostsStore((s) => s.load)

  const [selection, setSelection] = useState<AuditSelection | null>(null)
  const [tab, setTab] = useState('trades')

  useEffect(() => {
    void load()
  }, [load])

  const handleTabChange = (value: string) => {
    setTab(value)
    // Lazy-load costs: fetch once on first selection (the store's `loaded`
    // gate), never on mount. Later visits reuse the cache; failures retry
    // per panel inside CostsTab.
    if (value === 'costs' && !useCostsStore.getState().loaded) void loadCosts()
  }

  // Join map + equity model, recomputed when the fetched lists change identity.
  // Rows are ≤50, so the recompute cost is negligible.
  const runsById = useMemo(() => {
    const map = new Map<string, AgentRun>()
    for (const r of runs) map.set(r.id, r)
    return map
  }, [runs])

  const equityAtEntry = useMemo(() => makeEquityAtEntry(trades), [trades])

  const openTrade = (trade: Trade) => {
    const run = trade.agentRunId ? runsById.get(trade.agentRunId) : undefined
    setSelection({ kind: 'trade', trade, run, equityAtEntry: equityAtEntry(trade) })
  }

  const openRun = (run: AgentRun) => {
    setSelection({ kind: 'run', run })
  }

  return (
    <div className="mx-auto flex h-full max-w-7xl flex-col gap-4 px-4 py-6">
      {/* Header */}
      <div data-view-card className="flex items-end gap-3">
        <ScrollText strokeWidth={1.5} className="mb-1 size-6 text-muted-foreground" />
        <div>
          <h1 className="font-serif text-2xl tracking-tight">Audit</h1>
          <p className="text-xs text-muted-foreground">
            Every decision, every trade — fully traceable
          </p>
        </div>
      </div>

      <Tabs value={tab} onValueChange={handleTabChange} className="flex min-h-0 flex-1 flex-col gap-4">
        <TabsList data-view-card className="w-fit">
          <TabsTrigger value="trades">Trades</TabsTrigger>
          <TabsTrigger value="runs">Agent Runs</TabsTrigger>
          <TabsTrigger value="costs">AI Costs</TabsTrigger>
        </TabsList>

        <TabsContent value="trades" className="min-h-0 flex-1">
          {tradesError ? (
            <ErrorState label="trades" onRetry={() => void retryTrades()} />
          ) : tradesLoading && trades.length === 0 ? (
            <SheetSkeleton />
          ) : trades.length === 0 ? (
            <EmptyState
              icon={Inbox}
              title="No closed trades yet"
              hint="Loop-closed trades appear here newest-first once positions close — open legs are excluded."
              action={
                <Button variant="outline" size="sm" onClick={() => setTab('runs')}>
                  View agent runs
                </Button>
              }
            />
          ) : (
            <TradesTab trades={trades} loading={tradesLoading} onSelect={openTrade} />
          )}
        </TabsContent>
        <TabsContent value="runs" className="min-h-0 flex-1">
          {runsError ? (
            <ErrorState label="agent runs" onRetry={() => void retryRuns()} />
          ) : runsLoading && runs.length === 0 ? (
            <SheetSkeleton />
          ) : runs.length === 0 ? (
            <EmptyState
              icon={Inbox}
              title="No agent runs yet"
              hint="Runs appear here after the first setup triggers the pipeline."
              action={
                <Button variant="outline" size="sm" onClick={() => setTab('trades')}>
                  View trades
                </Button>
              }
            />
          ) : (
            <RunsTab runs={runs} loading={runsLoading} onSelect={openRun} />
          )}
        </TabsContent>
        <TabsContent value="costs" className="min-h-0 flex-1">
          <CostsTab />
        </TabsContent>
      </Tabs>

      <DetailSheet selection={selection} onOpenChange={(open) => !open && setSelection(null)} />
    </div>
  )
}
