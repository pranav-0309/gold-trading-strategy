/**
 * Transcript — the 5-agent debate log, styled as a chat with a subtle left
 * accent per agent row: icon + agent name + model (mono muted) + latency,
 * then the rationale text block. Rows stagger-fade in when the sheet opens.
 */
import { useRef } from 'react'
import type { AgentStep } from '@/api/contract'
import { gsap, prefersReducedMotion, useGSAP } from '@/lib/gsap'
import { fmtMs } from './format'
import { AGENT_META } from './bits'

export function Transcript({ steps }: { steps: AgentStep[] }) {
  const ref = useRef<HTMLDivElement>(null)

  useGSAP(
    () => {
      const el = ref.current
      if (!el) return
      const rows = el.querySelectorAll('[data-transcript-row]')
      if (rows.length === 0) return
      if (prefersReducedMotion()) {
        gsap.set(rows, { opacity: 1, x: 0 })
        return
      }
      gsap.fromTo(
        rows,
        { opacity: 0, x: -8 },
        { opacity: 1, x: 0, duration: 0.28, stagger: 0.06, ease: 'power2.out' },
      )
    },
    { scope: ref },
  )

  return (
    <div ref={ref} className="flex flex-col gap-2">
      {steps.map((step) => {
        const meta = AGENT_META[step.agent]
        const Icon = meta.icon
        return (
          <div
            key={step.agent}
            data-transcript-row=""
            className="rounded-r-lg border-l-2 border-foreground/15 bg-muted/40 px-3 py-2.5"
          >
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <Icon strokeWidth={1.5} className="size-4 shrink-0 text-muted-foreground" />
              <span className="text-xs font-medium">{meta.label}</span>
              <span className="font-mono text-[10px] text-muted-foreground">{step.model}</span>
              <span className="ml-auto font-mono text-[10px] text-muted-foreground/70">
                {fmtMs(step.latencyMs)}
              </span>
            </div>
            <p className="mt-1.5 text-xs leading-relaxed text-foreground/80">{step.output}</p>
          </div>
        )
      })}
    </div>
  )
}