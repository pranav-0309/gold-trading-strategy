import { useEffect, useState } from 'react'
import { Repeat2 } from 'lucide-react'
import type { LoopStatus } from '@/api/contract'
import { realLoopApi } from '@/api/real/rest'
import { cn } from '@/lib/utils'

const POLL_MS = 10_000

const DOT: Record<LoopStatus['state'], string> = {
  running: 'bg-profit motion-safe:animate-pulse',
  halted: 'bg-foreground/60',
  stopped: 'bg-muted-foreground/50',
}

const LABEL: Record<LoopStatus['state'], string> = {
  running: 'Loop running',
  halted: 'Loop halted',
  stopped: 'Loop stopped',
}

/**
 * Small live-loop status indicator for LiveView: state + reason, polled every
 * ~10s. Loop-only — the kill switch (flatten everything + pause) lives in
 * Settings and the dock, and is a different control.
 */
export function LoopStatusPill() {
  const [status, setStatus] = useState<LoopStatus | null>(null)

  useEffect(() => {
    let cancelled = false
    const load = async () => {
      try {
        const next = await realLoopApi.getLoopStatus()
        if (!cancelled) setStatus(next)
      } catch {
        // Keep the last known status; a failed poll is not a state change.
      }
    }
    void load()
    const id = setInterval(() => void load(), POLL_MS)
    return () => {
      cancelled = true
      clearInterval(id)
    }
  }, [])

  if (!status) return null

  return (
    <span
      role="status"
      title={
        status.reason
          ? `Live loop ${status.state}: ${status.reason}`
          : `Live loop ${status.state}`
      }
      className="inline-flex max-w-full items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] leading-none text-muted-foreground"
    >
      <Repeat2 strokeWidth={1.5} className="size-3 shrink-0" />
      <span aria-hidden className={cn('size-1.5 shrink-0 rounded-full', DOT[status.state])} />
      <span className="shrink-0">{LABEL[status.state]}</span>
      {status.reason ? (
        <span className="min-w-0 truncate font-mono">· {status.reason}</span>
      ) : null}
    </span>
  )
}
