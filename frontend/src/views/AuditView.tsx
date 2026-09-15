/**
 * Audit / History — "Every decision, every trade — fully traceable."
 *
 * Two tabs over one client-side cache (fetched once from the audit store, so
 * filter changes never refetch):
 *  - Trades: closed trades with search + filters + sorting, click → detail.
 *  - Agent Runs: every pipeline run (traded or not), click → detail.
 *
 * The detail Sheet joins trades ↔ runs client-side via `trade.agentRunId`.
 */
import { useEffect, useMemo, useState } from 'react'
import type { AgentRun, Trade } from '@/api/contract'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { ScrollText } from 'lucide-react'
import { TradesTab } from '@/components/audit/TradesTab'
import { RunsTab } from '@/components/audit/RunsTab'
import { DetailSheet, type AuditSelection } from '@/components/audit/DetailSheet'
import { ErrorState, SheetSkeleton } from '@/components/audit/bits'
import { makeEquityAtEntry } from '@/components/audit/format'
import { useAuditStore } from '@/store/audit'

export default function AuditView() {
  const trades = useAuditStore((s) => s.trades)
  const runs = useAuditStore((s) => s.runs)
  const loading = useAuditStore((s) => s.loading)
  const error = useAuditStore((s) => s.error)
  const load = useAuditStore((s) => s.load)

  const [selection, setSelection] = useState<AuditSelection | null>(null)
  const [tab, setTab] = useState('trades')

  useEffect(() => {
    void load()
  }, [load])

  // Join map + equity model, recomputed only when data lands.
  const runsById = useMemo(() => {
    const map = new Map<string, AgentRun>()
    for (const r of runs) map.set(r.id, r)
    return map
  }, [runs.length, loading]) // eslint-disable-line react-hooks/exhaustive-deps

  const equityAtEntry = useMemo(
    () => makeEquityAtEntry(trades),
    [trades.length, loading], // eslint-disable-line react-hooks/exhaustive-deps
  )

  const openTrade = (trade: Trade) => {
    const run = trade.agentRunId ? runsById.get(trade.agentRunId) : undefined
    setSelection({ kind: 'trade', trade, run, equityAtEntry: equityAtEntry(trade) })
  }

  const openRun = (run: AgentRun) => {
    setSelection({ kind: 'run', run })
  }

  const retry = () => void load()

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

      <Tabs value={tab} onValueChange={setTab} className="flex min-h-0 flex-1 flex-col gap-4">
        <TabsList data-view-card className="w-fit">
          <TabsTrigger value="trades">Trades</TabsTrigger>
          <TabsTrigger value="runs">Agent Runs</TabsTrigger>
        </TabsList>

        <TabsContent value="trades" className="min-h-0 flex-1">
          {error ? (
            <ErrorState label="audit data" onRetry={retry} />
          ) : loading ? (
            <SheetSkeleton />
          ) : (
            <TradesTab trades={trades} loading={false} onSelect={openTrade} />
          )}
        </TabsContent>
        <TabsContent value="runs" className="min-h-0 flex-1">
          {error ? (
            <ErrorState label="audit data" onRetry={retry} />
          ) : loading ? (
            <SheetSkeleton />
          ) : (
            <RunsTab runs={runs} loading={false} onSelect={openRun} />
          )}
        </TabsContent>
      </Tabs>

      <DetailSheet selection={selection} onOpenChange={(open) => !open && setSelection(null)} />
    </div>
  )
}
