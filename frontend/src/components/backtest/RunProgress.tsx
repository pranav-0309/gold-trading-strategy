import { useEffect, useRef, useState } from 'react'
import { Ban, Timer } from 'lucide-react'
import { stageMessages } from '@/store/backtest'
import { Button } from '@/components/ui/button'
import { Progress } from '@/components/ui/progress'

interface RunProgressProps {
  progress: number
  onCancel: () => void
}

function stageMessage(progress: number): string {
  const idx = Math.min(
    stageMessages.length - 1,
    Math.floor(Math.max(0, Math.min(1, progress)) * stageMessages.length),
  )
  return stageMessages[idx]
}

function fmtElapsed(seconds: number): string {
  const m = Math.floor(seconds / 60)
  const s = Math.floor(seconds % 60)
  return `${m}:${String(s).padStart(2, '0')}`
}

export function RunProgress({ progress, onCancel }: RunProgressProps) {
  const startRef = useRef(0)
  const [elapsed, setElapsed] = useState(0)

  useEffect(() => {
    startRef.current = Date.now()
    const id = setInterval(() => {
      setElapsed((Date.now() - startRef.current) / 1000)
    }, 200)
    return () => clearInterval(id)
  }, [])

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
            <p className="text-sm text-foreground">{stageMessage(progress)}</p>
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
