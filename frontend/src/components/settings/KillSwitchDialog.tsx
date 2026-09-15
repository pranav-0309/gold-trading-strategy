import { useState } from 'react'
import { toast } from 'sonner'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { HoldToConfirmButton } from '@/components/settings/HoldToConfirmButton'
import { useAppStore } from '@/store/app'

interface KillSwitchDialogProps {
  open: boolean
  onOpenChange: (v: boolean) => void
}

/**
 * The single kill-switch / resume confirm dialog. Both the Settings card and
 * the dock open this, so a click can never flatten positions — committing
 * always requires the hold-to-confirm control (instant click-confirm under
 * reduced motion, as `HoldToConfirmButton` provides).
 */
export function KillSwitchDialog({ open, onOpenChange }: KillSwitchDialogProps) {
  const paused = useAppStore((s) => s.systemState === 'paused')
  const triggerKillSwitch = useAppStore((s) => s.triggerKillSwitch)
  const resumeTrading = useAppStore((s) => s.resumeTrading)
  const [pending, setPending] = useState(false)

  const confirm = async () => {
    if (pending) return
    setPending(true)
    try {
      if (paused) {
        await resumeTrading()
        toast.success('Trading resumed — entries permitted again')
      } else {
        await triggerKillSwitch()
        toast.error('Kill switch triggered — positions flattened, entries blocked')
      }
      onOpenChange(false)
    } finally {
      setPending(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent showCloseButton={false}>
        <DialogHeader>
          <DialogTitle>{paused ? 'Resume trading?' : 'Trigger kill switch?'}</DialogTitle>
          <DialogDescription>
            {paused
              ? 'Live trading resumes and new agent runs are permitted again. Hold the button to confirm.'
              : 'All open positions are flattened at market and the system pauses. New agent runs are blocked. This cannot be undone — hold the button to confirm.'}
          </DialogDescription>
        </DialogHeader>
        <HoldToConfirmButton
          variant={paused ? 'default' : 'destructive'}
          onConfirm={() => void confirm()}
          disabled={pending}
          restingLabel={paused ? 'Hold to resume' : 'Hold to confirm'}
          instantLabel={paused ? 'Click to resume' : 'Click to confirm'}
          duration={1.5}
        />
        <p className="text-center text-[11px] text-muted-foreground">
          Releasing early cancels — no action is taken.
        </p>
      </DialogContent>
    </Dialog>
  )
}
