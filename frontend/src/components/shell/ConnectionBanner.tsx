import { Button } from '@/components/ui/button'
import { useConnectionStore } from '@/store/connection'

/**
 * The single global stream-liveness banner. Non-blocking (fixed pill above
 * the dock, pointer events only on the pill itself) — no per-view banners
 * exist anywhere else.
 */
export function ConnectionBanner() {
  const status = useConnectionStore((s) => s.status)
  const consecutiveFailures = useConnectionStore((s) => s.consecutiveFailures)
  const retry = useConnectionStore((s) => s.retry)

  if (status === 'connecting' || status === 'live') return null

  return (
    <div className="pointer-events-none fixed inset-x-0 bottom-20 z-50 flex justify-center px-4">
      <div
        role="status"
        className="pointer-events-auto flex items-center gap-3 rounded-full border bg-background/90 py-1.5 pr-1.5 pl-4 shadow-sm backdrop-blur-xl"
      >
        <span className="flex items-center gap-2 text-xs text-muted-foreground">
          <span
            aria-hidden
            className={
              status === 'reconnecting'
                ? 'size-1.5 animate-pulse rounded-full bg-foreground/60'
                : 'size-1.5 rounded-full bg-loss'
            }
          />
          {status === 'reconnecting'
            ? `Reconnecting to the live stream…${consecutiveFailures > 0 ? ` (attempt ${consecutiveFailures})` : ''}`
            : 'Stream offline — showing last known data.'}
        </span>
        <Button size="sm" variant="outline" className="h-7 rounded-full text-xs" onClick={retry}>
          {status === 'reconnecting' ? 'Retry now' : 'Reconnect'}
        </Button>
      </div>
    </div>
  )
}
