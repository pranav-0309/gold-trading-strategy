/**
 * AgentFeed — the live decision feed. One accordion entry per agent run
 * (newest first); expanding reveals the five-agent debate with each step's
 * rationale, model and latency. Newly arrived runs slide in.
 */
import { useRef } from 'react'
import { Radio } from 'lucide-react'
import type { AgentRun } from '@/api/contract'
import { gsap, prefersReducedMotion, useGSAP } from '@/lib/gsap'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Accordion, AccordionContent, AccordionItem, AccordionTrigger } from '@/components/ui/accordion'
import { AGENT_META, EmptyState, RunOutcomeBadge, TableSkeleton } from '@/components/audit/bits'
import { fmtDateTime, fmtMs, runLatencyMs } from '@/components/audit/format'

interface AgentFeedProps {
  runs: AgentRun[]
  loading: boolean
}

function StepRow({ step }: { step: AgentRun['steps'][number] }) {
  const meta = AGENT_META[step.agent]
  const Icon = meta.icon
  return (
    <div className="flex flex-col gap-1 border-l-2 border-foreground/15 bg-muted/40 px-2.5 py-2">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <Icon strokeWidth={1.5} className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="text-xs font-medium">{meta.label}</span>
        <span className="font-mono text-[10px] text-muted-foreground">{step.model}</span>
        <span
          title={`${meta.label} step latency`}
          className="ml-auto rounded-full border px-1.5 py-0.5 font-mono text-[10px] whitespace-nowrap text-muted-foreground"
        >
          {fmtMs(step.latencyMs)}
        </span>
      </div>
      <p className="text-xs leading-relaxed text-foreground/80">{step.output}</p>
    </div>
  )
}

export function AgentFeed({ runs, loading }: AgentFeedProps) {
  const listRef = useRef<HTMLDivElement>(null)
  const prevTopRef = useRef<string | null>(null)
  const topId = runs.length > 0 ? runs[0].id : null

  useGSAP(
    () => {
      const prev = prevTopRef.current
      prevTopRef.current = topId
      if (topId == null || prev == null || prev === topId) return
      const root = listRef.current
      if (!root) return
      const row = root.querySelector(`[data-run-id="${topId}"]`)
      if (!row) return
      if (prefersReducedMotion()) {
        gsap.set(row, { opacity: 1, y: 0 })
        return
      }
      gsap.fromTo(
        row,
        { opacity: 0, y: -10 },
        { opacity: 1, y: 0, duration: 0.32, ease: 'power2.out' },
      )
    },
    { dependencies: [topId], scope: listRef },
  )

  return (
    <Card data-view-card className="gap-3">
      <CardHeader className="pb-0">
        <CardTitle className="flex items-center gap-2 font-serif text-base">
          <Radio strokeWidth={1.5} className="size-4 text-muted-foreground" />
          Agent feed
          <span className="font-mono text-xs font-normal text-muted-foreground">
            {runs.length}
          </span>
        </CardTitle>
      </CardHeader>
      <CardContent className="px-0">
        {loading && runs.length === 0 ? (
          <TableSkeleton rows={5} />
        ) : runs.length === 0 ? (
          <EmptyState
            icon={Radio}
            title="No agent runs yet"
            hint="Pipeline decisions stream in here live"
          />
        ) : (
          <div ref={listRef}>
            <ScrollArea className="h-[520px]">
              <Accordion type="single" collapsible className="px-4">
                {runs.map((run) => (
                  <AccordionItem key={run.id} value={run.id} data-run-id={run.id}>
                    <AccordionTrigger className="py-2.5 hover:no-underline">
                      <div className="flex min-w-0 flex-1 flex-col gap-1 pr-2">
                        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                          <span className="font-mono text-[10px] text-muted-foreground">
                            {fmtDateTime(run.triggeredAt)}
                          </span>
                          <span className="font-mono text-[10px] text-muted-foreground/70">
                            {run.setup.timeframe}
                          </span>
                          <span className="ml-auto flex items-center gap-2">
                            <span className="font-mono text-[10px] text-muted-foreground/70">
                              {fmtMs(runLatencyMs(run))}
                            </span>
                            <RunOutcomeBadge outcome={run.outcome} />
                          </span>
                        </div>
                        <span className="text-xs leading-snug text-foreground/90">
                          {run.setup.description}
                        </span>
                      </div>
                    </AccordionTrigger>
                    <AccordionContent>
                      <div className="flex flex-col gap-1.5 pb-2">
                        <p className="text-[11px] font-medium tracking-widest text-muted-foreground uppercase">
                          Agent debate · {fmtMs(runLatencyMs(run))} total
                        </p>
                        {run.steps.length === 0 ? (
                          <p className="text-xs text-muted-foreground">
                            No agent steps recorded for this run.
                          </p>
                        ) : (
                          run.steps.map((step) => <StepRow key={step.agent} step={step} />)
                        )}
                      </div>
                    </AccordionContent>
                  </AccordionItem>
                ))}
              </Accordion>
            </ScrollArea>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
