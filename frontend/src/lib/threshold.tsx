/* oxlint-disable react/only-export-components -- spec mandates component + helpers in this one module */
import { useRef } from 'react'
import { cn } from '@/lib/utils'
import { gsap, prefersReducedMotion, useGSAP } from '@/lib/gsap'

/** Fill-color class for a threshold bar (0..1). */
export const thresholdBarClass = (ratio: number): string => {
  if (ratio >= 0.9) return 'bg-loss'
  if (ratio >= 0.7) return 'bg-amber-500 dark:bg-amber-400'
  return 'bg-foreground/40'
}

/**
 * Fraction of a loss cap consumed by `valueUsd`. Profit must not consume a
 * loss cap, so only negative values count; result is clamped to [0, 1].
 */
export const exportLossRatio = (valueUsd: number, capUsd: number): number => {
  if (!Number.isFinite(valueUsd) || !Number.isFinite(capUsd) || capUsd <= 0) return 0
  return Math.min(1, Math.max(0, -valueUsd / capUsd))
}

export function ThresholdBar({ ratio, className }: { ratio: number; className?: string }) {
  const fillRef = useRef<HTMLDivElement>(null)
  const clamped = Number.isFinite(ratio) ? Math.min(1, Math.max(0, ratio)) : 0

  useGSAP(
    () => {
      if (prefersReducedMotion() || !fillRef.current) return
      gsap.to(fillRef.current, {
        scaleX: clamped,
        duration: 0.4,
        ease: 'power2.out',
        overwrite: true,
      })
    },
    { dependencies: [clamped] },
  )

  return (
    <div className={cn('h-[3px] w-14 overflow-hidden rounded-full bg-foreground/10', className)}>
      <div
        ref={fillRef}
        className={cn('h-full w-full origin-left rounded-full', thresholdBarClass(clamped))}
        style={{ transform: `scaleX(${clamped})` }}
      />
    </div>
  )
}
