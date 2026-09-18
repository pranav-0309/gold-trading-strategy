/**
 * DetailSheet — the drill-down story of one trade or one agent run.
 *
 * Trade: summary header (measured excursion qualified) → TimesFM forecast
 * chart → agent debate transcript (upgraded to the full run detail when the
 * linked run resolves) → risk calculation inputs → outcome banner.
 * Run without a trade: summary header → full setup bundle → transcript →
 * proposed trade (if any) → forecast ref + provenance + totals → why it
 * passed/vetoed (risk step text).
 *
 * Live-loop honesty: loop-closed trades serve rMultiple/mfe/mae as 0.0 (no
 * live code computes them), so a triple-zero trade renders those fields as
 * "n/a (live)" instead of measured zeros. Backtest trades carry real values
 * and render normally. Genuine measured triple-zeros are indistinguishable
 * from unmeasured ones — the ambiguity resolves toward honesty.
 */
import { useEffect, type ReactNode } from 'react'
import type { AgentRun, AgentStep, Trade } from '@/api/contract'
import { cn } from '@/lib/utils'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import { Button } from '@/components/ui/button'
import { Separator } from '@/components/ui/separator'
import { Skeleton } from '@/components/ui/skeleton'
import { useAuditStore, type AgentRunDetail } from '@/store/audit'
import { ForecastChart } from './ForecastChart'
import { RiskInputs } from './RiskInputs'
import { Transcript } from './Transcript'
import { DirectionBadge, OutcomeBadge } from './bits'
import {
  SESSION_LABELS,
  fmtDateTime,
  fmtDuration,
  fmtMs,
  fmtPrice,
  fmtR,
  fmtUsd,
  fmtUsdPlain,
  runLatencyMs,
} from './format'

export type AuditSelection =
  | { kind: 'trade'; trade: Trade; run?: AgentRun; equityAtEntry?: number }
  | { kind: 'run'; run: AgentRun }

interface DetailSheetProps {
  selection: AuditSelection | null
  onOpenChange: (open: boolean) => void
}

/**
 * True when the trade's excursion fields are the live loop's unmeasured
 * 0.0 pass-through (never computed, never fabricated).
 */
function isLiveUnmeasured(trade: Trade): boolean {
  return trade.rMultiple === 0 && trade.mfe === 0 && trade.mae === 0
}

function SectionLabel({ children }: { children: ReactNode }) {
  return (
    <h4 className="text-[11px] font-medium tracking-widest text-muted-foreground uppercase">
      {children}
    </h4>
  )
}

/** Compact mono stat for the trade summary header. */
function Stat({
  label,
  value,
  tone,
  title,
}: {
  label: string
  value: string
  tone?: 'profit' | 'loss'
  title?: string
}) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-[10px] text-muted-foreground">{label}</span>
      <span
        title={title}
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

function MetaRow({ label, value, mono = true }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-1">
      <span className="text-[11px] text-muted-foreground">{label}</span>
      <span
        className={cn(
          'text-right text-xs break-all text-foreground',
          mono && 'font-numeric font-mono',
        )}
      >
        {value}
      </span>
    </div>
  )
}

/** Best-available steps: full detail first, list summary as fallback. */
function useRunDetail(runId: string | undefined, summary: AgentRun | undefined) {
  const detail = useAuditStore((s) => (runId ? s.runDetails[runId] : undefined))
  const loadingId = useAuditStore((s) => s.detailLoadingId)
  const error = useAuditStore((s) => s.detailError)
  const failedId = useAuditStore((s) => s.detailFailedId)
  const loadRunDetail = useAuditStore((s) => s.loadRunDetail)

  useEffect(() => {
    if (runId) void loadRunDetail(runId)
  }, [runId, loadRunDetail])

  const steps: AgentStep[] = detail?.steps ?? summary?.steps ?? []
  return {
    detail,
    steps,
    loading: loadingId === runId,
    error: failedId === runId ? error : null,
    retry: () => {
      if (runId) void loadRunDetail(runId, { reload: true })
    },
  }
}

function DetailError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-loss/40 bg-loss/5 px-3 py-2.5">
      <p className="text-xs text-foreground/80">{message}</p>
      <div>
        <Button variant="outline" size="sm" onClick={onRetry}>
          Retry
        </Button>
      </div>
    </div>
  )
}

function TradeBody({
  trade,
  run,
  equityAtEntry,
}: {
  trade: Trade
  run?: AgentRun
  equityAtEntry?: number
}) {
  const live = isLiveUnmeasured(trade)
  const linked = useRunDetail(run?.id, run)
  const debateSteps = linked.steps
  const debateTotalMs = debateSteps.reduce((s, step) => s + step.latencyMs, 0)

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
        <Stat
          label="MFE"
          value={live ? 'n/a (live)' : fmtUsdPlain(trade.mfe)}
          title={
            live
              ? 'The live loop does not record excursion — showing n/a instead of a fabricated zero'
              : undefined
          }
        />
        <Stat
          label="MAE"
          value={live ? 'n/a (live)' : fmtUsdPlain(trade.mae)}
          title={
            live
              ? 'The live loop does not record excursion — showing n/a instead of a fabricated zero'
              : undefined
          }
        />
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
          <SectionLabel>Agent debate · {fmtMs(debateTotalMs)} total latency</SectionLabel>
          <Transcript steps={debateSteps} />
          {linked.error ? (
            <DetailError message={linked.error} onRetry={linked.retry} />
          ) : null}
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
        <RiskInputs trade={trade} equityAtEntry={equityAtEntry ?? 25_000} />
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
          title={
            live
              ? 'The live loop does not compute R multiples — showing n/a instead of a fabricated zero'
              : undefined
          }
          className={cn(
            'font-numeric font-mono text-sm',
            live
              ? 'text-muted-foreground'
              : trade.rMultiple > 0.05
                ? 'text-profit'
                : trade.rMultiple < -0.05
                  ? 'text-loss'
                  : 'text-muted-foreground',
          )}
        >
          {live ? 'n/a (live)' : fmtR(trade.rMultiple)}
        </span>
      </div>

      {/* e) Why it closed — served by the backend; "—" when absent */}
      <div className="rounded-lg border bg-muted/30 px-3 py-1.5">
        <MetaRow label="Close reason" value={trade.closeReason ?? '—'} mono={false} />
      </div>
    </>
  )
}

function SetupBundle({ detail }: { detail: AgentRunDetail }) {
  const setup = detail.setupFull
  if (!setup) return null
  return (
    <section className="flex flex-col gap-2">
      <SectionLabel>Setup bundle</SectionLabel>
      <div className="rounded-lg border bg-muted/30 px-3 py-2">
        {setup.direction ? <MetaRow label="Direction" value={setup.direction} mono={false} /> : null}
        {setup.triggerPrice != null ? (
          <MetaRow label="Trigger price" value={fmtPrice(setup.triggerPrice)} />
        ) : null}
        {setup.atr != null ? <MetaRow label="ATR at trigger" value={fmtPrice(setup.atr)} /> : null}
        {setup.triggerTimeMs != null ? (
          <MetaRow label="Trigger time" value={`${fmtDateTime(setup.triggerTimeMs)} UTC`} />
        ) : null}
        {setup.reasonCodes?.length ? (
          <MetaRow label="Reason codes" value={setup.reasonCodes.join(', ')} mono={false} />
        ) : null}
      </div>
    </section>
  )
}

function Provenance({ detail }: { detail: AgentRunDetail }) {
  const forecastRef = detail.forecastRef ?? detail.provenance?.forecast_ref ?? null
  const provenance = detail.provenance
  const totals = detail.totals
  const hasTotals = totals != null && Object.keys(totals).length > 0
  if (!provenance && forecastRef == null && !hasTotals) return null

  return (
    <section className="flex flex-col gap-2">
      <SectionLabel>Forecast & provenance</SectionLabel>
      <div className="rounded-lg border bg-muted/30 px-3 py-2">
        <MetaRow label="Forecast ref" value={forecastRef ?? 'none linked'} />
        {provenance ? (
          <>
            <MetaRow
              label="Forecast"
              value={
                provenance.forecast_degraded
                  ? `degraded${provenance.forecast_error ? ` — ${provenance.forecast_error}` : ''}`
                  : 'ok'
              }
              mono={false}
            />
            <MetaRow
              label="Calendar"
              value={
                provenance.calendar_stale
                  ? `stale${provenance.calendar_reason ? ` — ${provenance.calendar_reason}` : ''}`
                  : 'fresh'
              }
              mono={false}
            />
            <MetaRow
              label="News"
              value={
                provenance.news_degraded
                  ? `degraded${provenance.news_reason ? ` — ${provenance.news_reason}` : ''}`
                  : 'ok'
              }
              mono={false}
            />
          </>
        ) : null}
        {hasTotals
          ? Object.entries(totals).map(([key, value]) => (
              <MetaRow
                key={key}
                label={key}
                value={
                  value == null
                    ? '—'
                    : typeof value === 'boolean'
                      ? value
                        ? 'yes'
                        : 'no'
                      : typeof value === 'number' &&
                          /cost|usd/i.test(key)
                        ? fmtUsdPlain(value)
                        : String(value)
                }
              />
            ))
          : null}
      </div>
    </section>
  )
}

function RunBody({ run }: { run: AgentRun }) {
  const full = useRunDetail(run.id, run)
  const shown = full.detail ?? run
  const proposal = shown.proposedTrade
  const riskStep = full.steps.find((s) => s.agent === 'risk')
  const totalMs = full.steps.length > 0 ? full.steps.reduce((s, step) => s + step.latencyMs, 0) : runLatencyMs(run)

  return (
    <>
      {/* Summary header */}
      <div className="grid grid-cols-3 gap-x-4 gap-y-3">
        <Stat label="Triggered" value={fmtDateTime(shown.triggeredAt)} />
        <Stat label="Timeframe" value={shown.setup.timeframe} />
        <Stat label="Latency" value={fmtMs(totalMs)} />
      </div>
      <p className="text-xs leading-relaxed text-foreground/80">{shown.setup.description}</p>

      {full.loading && !full.detail ? (
        <div className="flex flex-col gap-2" aria-label="Loading full run detail">
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-16 w-full" />
        </div>
      ) : null}

      {full.detail ? (
        <>
          <Separator />
          <SetupBundle detail={full.detail} />
        </>
      ) : null}

      <Separator />

      {/* Transcript — per-step latency renders per row; total in the label */}
      <section className="flex flex-col gap-2">
        <SectionLabel>Agent debate · {fmtMs(totalMs)} total latency</SectionLabel>
        <Transcript steps={full.steps} />
      </section>

      {full.error ? (
        <>
          <Separator />
          <DetailError message={full.error} onRetry={full.retry} />
        </>
      ) : null}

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

      {full.detail ? (
        <>
          <Separator />
          <Provenance detail={full.detail} />
        </>
      ) : null}

      <Separator />

      {/* Why it passed / vetoed — risk step text, plus the stored reason */}
      <section className="flex flex-col gap-2">
        <SectionLabel>
          {shown.outcome === 'trade'
            ? 'Why it traded'
            : shown.outcome === 'veto'
              ? 'Why it was vetoed'
              : 'Why it passed'}
        </SectionLabel>
        <p className="rounded-lg border bg-muted/30 px-3 py-2.5 text-xs leading-relaxed text-foreground/80">
          {riskStep?.output ?? 'No risk step recorded for this run.'}
        </p>
        {full.detail?.reason ? (
          <p className="rounded-lg border bg-muted/30 px-3 py-2.5 font-mono text-[11px] leading-relaxed text-muted-foreground">
            {full.detail.reason}
          </p>
        ) : null}
      </section>
    </>
  )
}

export function DetailSheet({ selection, onOpenChange }: DetailSheetProps) {
  return (
    <Sheet open={selection != null} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-lg">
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
                  ? `Opened ${fmtDateTime(selection.trade.openedAt)} UTC · ${SESSION_LABELS[selection.trade.session]} session`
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
