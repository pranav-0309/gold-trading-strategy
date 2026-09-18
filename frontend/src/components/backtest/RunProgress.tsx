import { useEffect, useState } from 'react'
import { Ban, Timer } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Progress } from '@/components/ui/progress'

interface RunProgressProps {
  progress: number
  status: 'queued' | 'running'
  /** Server run start, UTC epoch ms — elapsed is measured from here. Falls
   * back to mount time when the run object isn't selected yet. */
  startedAt?: number
  onCancel: () => void
}

function fmtElapsed(seconds: number): string {
  const m = Math.floor(seconds / 60)
  const s = Math.floor(seconds % 60)
  return `${m}:${String(s).padStart(2, '0')}`
}

export function RunProgress({ progress, status, startedAt, onCancel }: RunProgressProps) {
  const [elapsed, setElapsed] = useState(() =>
    startedAt != null ? Math.max(0, (Date.now() - startedAt) / 1000) : 0,
  )

  useEffect(() => {
    const anchor = startedAt ?? Date.now()
    const id = setInterval(() => {
      setElapsed(Math.max(0, (Date.now() - anchor) / 1000))
    }, 200)
    return () => clearInterval(id)
  }, [startedAt])

  const pct = Math.round(Math.max(0, Math.min(1, progress)) * 100)

  return (
    <div data-view-card className="rounded-xl bg-card p-4 ring-1 ring-foreground/10">
      <div className="flex flex-col gap-3">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <span className="relative flex size-2 shrink-0">
              <span className="absolute inline-flex size-full rounded-full bg-foreground/40 motion-safe:animate-ping" />
              <span className="relative inline-flex size-2 rounded-full bg-foreground/70" />
            </span>
            <p className="text-sm text-foreground">
              {status === 'queued' ? 'Run queued…' : 'Run running…'}
            </p>
          </div>
          <span className="font-mono font-numeric text-xs text-muted-foreground">{pct}%</span>
        </div>

        <Progress value={pct} aria-label="Backtest progress" />

        <div className="flex items-center justify-between gap-3">
          <span className="flex items-center gap-1.5 font-mono font-numeric text-[11px] text-muted-foreground">
            <Timer strokeWidth={1.5} className="size-3.5" />
            {fmtElapsed(elapsed)}
          </span>
          <Button type="button" variant="outline" size="sm" onClick={onCancel} className="h-7 gap-1.5">
            <Ban strokeWidth={1.5} className="size-3.5" />
            Cancel
          </Button>
        </div>
      </div>
    </div>
  )
}
