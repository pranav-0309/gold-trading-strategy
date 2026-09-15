/**
 * DetailSheet — the drill-down story of one trade or one agent run.
 *
 * Trade: summary header → TimesFM forecast chart → agent debate transcript →
 * risk calculation inputs → outcome banner.
 * Run without a trade: summary header → transcript → proposed trade (if any)
 * → why it passed/vetoed (risk step text).
 */
import type { ReactNode } from 'react'
import type { AgentRun, Trade } from '@/api/contract'
import { cn } from '@/lib/utils'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import { Separator } from '@/components/ui/separator'
import { ForecastChart } from './ForecastChart'
import { RiskInputs } from './RiskInputs'
import { Transcript } from './Transcript'
import { DirectionBadge, OutcomeBadge } from './bits'
import {
  fmtDateTime,
  fmtDuration,
  fmtMs,
  fmtPrice,
  fmtR,
  fmtUsd,
  runLatencyMs,
} from './format'

export type AuditSelection =
  | { kind: 'trade'; trade: Trade; run?: AgentRun; equityAtEntry?: number }
  | { kind: 'run'; run: AgentRun }

interface DetailSheetProps {
  selection: AuditSelection | null
  onOpenChange: (open: boolean) => void
}

function SectionLabel({ children }: { children: ReactNode }) {
  return (
    <h4 className="text-[11px] font-medium tracking-widest text-muted-foreground uppercase">
      {children}
    </h4>
  )
}

/** Compact mono stat for the trade summary header. */
function Stat({ label, value, tone }: { label: string; value: string; tone?: 'profit' | 'loss' }) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-[10px] text-muted-foreground">{label}</span>
      <span
        className={cn(
          'font-numeric font-mono text-sm',
          tone === 'profit' && 'text-profit',
          tone === 'loss' && 'text-loss',
        )}
      >
        {value}
      </span>
    </div>
  )
}

function TradeBody({ trade, run, equityAtEntry }: { trade: Trade; run?: AgentRun; equityAtEntry?: number }) {
  return (
    <>
      {/* Summary header */}
      <div className="grid grid-cols-3 gap-x-4 gap-y-3">
        <Stat label="Entry" value={fmtPrice(trade.entry)} />
        <Stat label="Exit" value={fmtPrice(trade.exit)} />
        <Stat
          label="P&L"
          value={fmtUsd(trade.pnl)}
          tone={trade.pnl > 0 ? 'profit' : trade.pnl < 0 ? 'loss' : undefined}
        />
        <Stat label="SL" value={fmtPrice(trade.sl)} />
        <Stat label="TP" value={fmtPrice(trade.tp)} />
        <Stat label="Lots" value={trade.lots.toFixed(2)} />
      </div>

      <Separator />

      {/* a) TimesFM forecast block */}
      <section className="flex flex-col gap-2">
        <SectionLabel>TimesFM forecast at entry</SectionLabel>
        <ForecastChart trade={trade} />
        <p className="text-[10px] text-muted-foreground/70">
          Solid: realized path into entry · dashed: point forecast · shaded: 80% quantile band
          (derived from entry/SL/TP)
        </p>
      </section>

      <Separator />

      {/* b) Agent debate transcript */}
      {run ? (
        <section className="flex flex-col gap-2">
          <SectionLabel>Agent debate · {fmtMs(runLatencyMs(run))} total latency</SectionLabel>
          <Transcript steps={run.steps} />
        </section>
      ) : (
        <p className="text-xs text-muted-foreground">
          No agent run is linked to this trade (manual or stream-closed position).
        </p>
      )}

      {run ? <Separator /> : null}

      {/* c) Risk calculation inputs */}
      <section className="flex flex-col gap-2">
        <SectionLabel>Risk calculation inputs</SectionLabel>
        <RiskInputs
          trade={trade}
          equityAtEntry={equityAtEntry ?? 25_000}
        />
      </section>

      <Separator />

      {/* d) Final outcome banner */}
      <div
        className={cn(
          'flex items-center justify-between rounded-lg border px-3 py-2.5',
          trade.outcome === 'win' && 'border-profit/40 bg-profit/5',
          trade.outcome === 'loss' && 'border-loss/40 bg-loss/5',
        )}
      >
        <span className="flex items-center gap-2">
          <OutcomeBadge outcome={trade.outcome} />
          <span className="text-xs text-muted-foreground">
            Closed {fmtDateTime(trade.closedAt)} UTC · held {fmtDuration(trade.openedAt, trade.closedAt)}
          </span>
        </span>
        <span
          className={cn(
            'font-numeric font-mono text-sm',
            trade.rMultiple > 0.05 ? 'text-profit' : trade.rMultiple < -0.05 ? 'text-loss' : 'text-muted-foreground',
          )}
        >
          {fmtR(trade.rMultiple)}
        </span>
      </div>
    </>
  )
}

function RunBody({ run }: { run: AgentRun }) {
  const riskStep = run.steps.find((s) => s.agent === 'risk')
  const proposal = run.proposedTrade

  return (
    <>
      {/* Summary header */}
      <div className="grid grid-cols-3 gap-x-4 gap-y-3">
        <Stat label="Triggered" value={fmtDateTime(run.triggeredAt)} />
        <Stat label="Timeframe" value={run.setup.timeframe} />
        <Stat label="Latency" value={fmtMs(runLatencyMs(run))} />
      </div>
      <p className="text-xs leading-relaxed text-foreground/80">{run.setup.description}</p>

      <Separator />

      {/* Transcript */}
      <section className="flex flex-col gap-2">
        <SectionLabel>Agent debate</SectionLabel>
        <Transcript steps={run.steps} />
      </section>

      {proposal ? <Separator /> : null}

      {/* Proposed trade */}
      {proposal ? (
        <section className="flex flex-col gap-2">
          <SectionLabel>Proposed trade</SectionLabel>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border bg-muted/30 px-3 py-2.5">
            <DirectionBadge direction={proposal.direction} />
            <Stat label="Entry" value={fmtPrice(proposal.entry)} />
            <Stat label="SL" value={fmtPrice(proposal.sl)} />
            <Stat label="TP" value={fmtPrice(proposal.tp)} />
            <Stat label="Lots" value={proposal.lots.toFixed(2)} />
          </div>
        </section>
      ) : null}

      <Separator />

      {/* Why it passed / vetoed — risk step text */}
      <section className="flex flex-col gap-2">
        <SectionLabel>
          {run.outcome === 'trade' ? 'Why it traded' : run.outcome === 'veto' ? 'Why it was vetoed' : 'Why it passed'}
        </SectionLabel>
        <p className="rounded-lg border bg-muted/30 px-3 py-2.5 text-xs leading-relaxed text-foreground/80">
          {riskStep?.output ?? 'No risk step recorded for this run.'}
        </p>
      </section>
    </>
  )
}

export function DetailSheet({ selection, onOpenChange }: DetailSheetProps) {
  return (
    <Sheet open={selection != null} onOpenChange={onOpenChange}>
      <SheetContent
        side="right"
        className="w-full overflow-y-auto sm:max-w-lg"
      >
        {selection ? (
          <>
            <SheetHeader>
              <SheetTitle className="flex items-center gap-2">
                {selection.kind === 'trade' ? (
                  <>
                    <DirectionBadge direction={selection.trade.direction} />
                    <span className="font-mono text-sm font-normal text-muted-foreground">
                      {selection.trade.id}
                    </span>
                  </>
                ) : (
                  <span className="font-mono text-sm font-normal text-muted-foreground">
                    {selection.run.id}
                  </span>
                )}
              </SheetTitle>
              <SheetDescription>
                {selection.kind === 'trade'
                  ? `Opened ${fmtDateTime(selection.trade.openedAt)} UTC · ${selection.trade.session} session`
                  : 'Agent run — no silent decisions'}
              </SheetDescription>
            </SheetHeader>
            <div className="flex flex-1 flex-col gap-4 overflow-y-auto px-4 pb-6">
              {selection.kind === 'trade' ? (
                <TradeBody
                  trade={selection.trade}
                  run={selection.run}
                  equityAtEntry={selection.equityAtEntry}
                />
              ) : (
                <RunBody run={selection.run} />
              )}
            </div>
          </>
        ) : null}
      </SheetContent>
    </Sheet>
  )
}