import { useState } from 'react'
import { Power } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { KillSwitchDialog } from '@/components/settings/KillSwitchDialog'
import { useAppStore } from '@/store/app'

/**
 * Kill switch — deliberate, scary-by-design. Outlined card + large Power icon;
 * triggering/resuming both go through the shared hold-to-confirm dialog, so the
 * topbar pill and dock badge flip instantly.
 */
export function KillSwitchCard() {
  const paused = useAppStore((s) => s.systemState === 'paused')
  const killWarning = useAppStore((s) => s.killWarning)
  const failedCount = killWarning?.length ?? 0
  const [open, setOpen] = useState(false)

  return (
    <div
      className={cn(
        'flex flex-col gap-6 rounded-xl border-2 bg-card p-6',
        paused ? 'border-loss/50' : 'border-foreground/20',
      )}
    >
      <div className="flex items-start gap-5">
        <div
          className={cn(
            'flex size-12 shrink-0 items-center justify-center rounded-full border-2',
            paused ? 'border-loss/60 text-loss' : 'border-foreground/25 text-foreground',
          )}
        >
          <Power className="size-6" strokeWidth={1.5} />
        </div>
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span
              className={cn(
                'size-2 shrink-0 rounded-full',
                paused ? 'bg-loss' : 'bg-profit motion-safe:animate-pulse',
              )}
            />
            <span className="font-mono text-sm font-medium tracking-wide">
              {paused
                ? failedCount > 0
                  ? `PAUSED — ENTRIES BLOCKED, ${failedCount} POSITION(S) FAILED TO CLOSE`
                  : 'PAUSED — ALL POSITIONS FLATTENED, ENTRIES BLOCKED'
                : 'ACTIVE — SYSTEM TRADING'}
            </span>
          </div>
          <p className="mt-2 text-xs text-muted-foreground">
            {paused
              ? 'Manual re-enable required — a second hold-to-confirm resumes live trading.'
              : 'Triggering flattens every open position at market and blocks new agent entries.'}
          </p>
        </div>
      </div>

      <Button
        variant={paused ? 'default' : 'destructive'}
        className="h-10 w-full justify-center font-medium"
        onClick={() => setOpen(true)}
      >
        {paused ? 'Resume trading' : 'Trigger kill switch'}
      </Button>

      {paused && failedCount > 0 && killWarning ? (
        <div
          role="alert"
          className="rounded-lg border border-loss/40 bg-loss/5 px-3 py-2.5 text-xs text-foreground/80"
        >
          <p className="font-medium">
            Paused, but {failedCount} position(s) failed to close:
          </p>
          <ul className="mt-1 flex max-h-24 flex-col gap-0.5 overflow-y-auto font-mono text-[11px]">
            {killWarning.map((ticket) => (
              <li key={ticket}>{ticket}</li>
            ))}
          </ul>
        </div>
      ) : null}

      <KillSwitchDialog open={open} onOpenChange={setOpen} />
    </div>
  )
}
