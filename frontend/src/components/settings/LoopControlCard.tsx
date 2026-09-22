import { useEffect, useState } from 'react'
import { Repeat2 } from 'lucide-react'
import type { LoopStatus } from '@/api/contract'
import { isApiError } from '@/api/real/client'
import { realLoopApi } from '@/api/real/rest'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { cn } from '@/lib/utils'

/**
 * Compact live-loop control card. Deliberately NOT red / NOT destructive:
 * stopping the loop only stops new entries (open positions keep being
 * managed), while the kill switch flattens everything and pauses. The copy
 * below states that difference so the two can never be confused at a glance.
 */
export function LoopControlCard() {
  const [status, setStatus] = useState<LoopStatus | null>(null)
  const [loading, setLoading] = useState(true)
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    void realLoopApi
      .getLoopStatus()
      .then((s) => {
        if (!cancelled) setStatus(s)
      })
      .catch(() => {
        if (!cancelled) setNotice('Could not reach the loop status endpoint.')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [])

  const refresh = async () => {
    setLoading(true)
    setNotice(null)
    try {
      setStatus(await realLoopApi.getLoopStatus())
    } catch (err) {
      setNotice(err instanceof Error ? err.message : 'Loop status request failed.')
    } finally {
      setLoading(false)
    }
  }

  const start = async () => {
    if (busy) return
    setBusy(true)
    setNotice(null)
    try {
      setStatus(await realLoopApi.startLoop())
    } catch (err) {
      // 409 = already running — report it honestly, it is not a failure.
      if (isApiError(err) && err.status === 409) {
        setNotice('Loop is already running — no action taken.')
        await refreshStatusOnly()
      } else {
        setNotice(err instanceof Error ? err.message : 'Loop start failed.')
      }
    } finally {
      setBusy(false)
    }
  }

  const refreshStatusOnly = async () => {
    try {
      setStatus(await realLoopApi.getLoopStatus())
    } catch {
      // The honest 409 notice above already stands on its own.
    }
  }

  const stop = async () => {
    if (busy) return
    const cleaned = reason.trim()
    if (cleaned.length === 0) {
      setNotice('A stop reason is required (1–280 characters).')
      return
    }
    setBusy(true)
    setNotice(null)
    try {
      setStatus(await realLoopApi.stopLoop(cleaned))
      setReason('')
    } catch (err) {
      // 422 = the server rejected the reason — surface its message verbatim.
      setNotice(err instanceof Error ? err.message : 'Loop stop failed.')
    } finally {
      setBusy(false)
    }
  }

  const state = status?.state
  // Exactly one action is live at a time: the running loop can only be stopped,
  // a non-running one can only be started. The live action is the solid
  // (primary) button; the other stays outlined and disabled so "can you press
  // this?" is legible at a glance.
  const isRunning = state === 'running'

  return (
    <div className="flex flex-col gap-4 rounded-xl border bg-card p-6">
      <div className="flex items-start gap-5">
        <div className="flex size-12 shrink-0 items-center justify-center rounded-full border border-foreground/25 text-foreground">
          <Repeat2 className="size-6" strokeWidth={1.5} />
        </div>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-sm font-medium tracking-wide">
              {loading ? 'LOOP — LOADING…' : `LOOP — ${state?.toUpperCase() ?? 'UNKNOWN'}`}
            </span>
          </div>
          <p className="mt-2 text-xs text-muted-foreground">
            Stops new entries only — open positions keep being managed. This is not the kill
            switch, which flattens everything and pauses.
          </p>
          {status?.reason ? (
            <p className="mt-1 truncate font-mono text-[11px] text-muted-foreground">
              Reason: {status.reason}
            </p>
          ) : null}
        </div>
      </div>

      <div className="flex flex-col gap-2">
        <Input
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          placeholder="Stop reason (required, 1–280 chars)"
          maxLength={280}
          className="h-8"
          aria-label="Loop stop reason"
          disabled={busy || !isRunning}
        />
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant={isRunning ? 'outline' : 'default'}
            className="h-8"
            onClick={() => void start()}
            disabled={busy || loading || isRunning}
          >
            Start loop
          </Button>
          <Button
            size="sm"
            variant={isRunning ? 'default' : 'outline'}
            className="h-8"
            onClick={() => void stop()}
            disabled={busy || loading || !isRunning}
          >
            Stop loop
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="h-8 text-xs"
            onClick={() => void refresh()}
            disabled={busy || loading}
          >
            Refresh
          </Button>
        </div>
      </div>

      {notice ? (
        <p role="status" className={cn('text-xs text-muted-foreground')}>
          {notice}
        </p>
      ) : null}
    </div>
  )
}
