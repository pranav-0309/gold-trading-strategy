import { useCallback, useEffect, useRef } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent, PointerEvent as ReactPointerEvent } from 'react'
import type { VariantProps } from 'class-variance-authority'
import { gsap, prefersReducedMotion } from '@/lib/gsap'
import { cn } from '@/lib/utils'
import { Button, type buttonVariants } from '@/components/ui/button'

/** Radial progress ring geometry (SVG units). */
const RADIUS = 7
const CIRCUMFERENCE = 2 * Math.PI * RADIUS

interface HoldToConfirmButtonProps {
  /** Fired once the hold completes (or immediately on click under reduced motion). */
  onConfirm: () => void
  /** Hold duration in seconds. */
  duration?: number
  restingLabel?: string
  /** Label used instead of the hold pattern when the user prefers reduced motion. */
  instantLabel?: string
  variant?: VariantProps<typeof buttonVariants>['variant']
  className?: string
  disabled?: boolean
}

/**
 * Press-and-hold confirm control. Pointerdown starts a GSAP tween that sweeps
 * a radial stroke fill around a ring icon while the label counts down the
 * remaining seconds; releasing early (pointerup / leave / cancel / blur)
 * kills the tween and reverses the fill quickly. Mouse + touch both go
 * through pointer events (pointer capture keeps touch releases on-target).
 * Reduced motion: renders an instant click-confirm button instead.
 */
export function HoldToConfirmButton({
  onConfirm,
  duration = 1.5,
  restingLabel = 'Hold to confirm',
  instantLabel = 'Confirm',
  variant = 'default',
  className,
  disabled = false,
}: HoldToConfirmButtonProps) {
  const circleRef = useRef<SVGCircleElement>(null)
  const labelRef = useRef<HTMLSpanElement>(null)
  const tweenRef = useRef<gsap.core.Timeline | null>(null)
  const holdingRef = useRef(false)
  const reduced = prefersReducedMotion()

  const setLabel = useCallback(
    (t: number) => {
      if (labelRef.current) {
        labelRef.current.textContent = `${restingLabel}… ${t.toFixed(1)}s`
      }
    },
    [restingLabel],
  )

  const cancel = useCallback(() => {
    if (!holdingRef.current) return
    holdingRef.current = false
    tweenRef.current?.kill()
    tweenRef.current = null
    if (circleRef.current) {
      gsap.to(circleRef.current, {
        strokeDashoffset: CIRCUMFERENCE,
        duration: 0.3,
        ease: 'power2.out',
        overwrite: true,
      })
    }
    setLabel(duration)
  }, [duration, setLabel])

  const start = useCallback(
    (e: ReactPointerEvent<HTMLButtonElement>) => {
      if (reduced || holdingRef.current || !circleRef.current) return
      holdingRef.current = true
      e.currentTarget.setPointerCapture?.(e.pointerId)
      const countdown = { t: duration }
      tweenRef.current = gsap
        .timeline({
          onComplete: () => {
            holdingRef.current = false
            tweenRef.current = null
            onConfirm()
          },
        })
        .to(countdown, { t: 0, duration, ease: 'none', onUpdate: () => setLabel(countdown.t) }, 0)
        .fromTo(
          circleRef.current,
          { strokeDashoffset: CIRCUMFERENCE },
          { strokeDashoffset: 0, duration, ease: 'none' },
          0,
        )
    },
    [reduced, duration, onConfirm, setLabel],
  )

  const handleKeyDown = useCallback(
    (e: ReactKeyboardEvent<HTMLButtonElement>) => {
      // Keyboard path: a deliberate keypress is its own confirmation (there is
      // no onClick handler, so the default button activation does nothing).
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault()
        if (!holdingRef.current) onConfirm()
      }
    },
    [onConfirm],
  )

  // Kill any in-flight tween on unmount.
  useEffect(
    () => () => {
      tweenRef.current?.kill()
    },
    [],
  )

  if (reduced) {
    return (
      <Button
        type="button"
        variant={variant}
        className={cn('h-11 w-full', className)}
        onClick={onConfirm}
        disabled={disabled}
      >
        {instantLabel}
      </Button>
    )
  }

  return (
    <Button
      type="button"
      variant={variant}
      disabled={disabled}
      className={cn(
        'h-11 w-full touch-none justify-center gap-2.5 font-mono text-sm tabular-nums select-none',
        className,
      )}
      onPointerDown={start}
      onPointerUp={cancel}
      onPointerLeave={cancel}
      onPointerCancel={cancel}
      onBlur={cancel}
      onKeyDown={handleKeyDown}
      onContextMenu={(e) => e.preventDefault()}
    >
      <svg viewBox="0 0 18 18" className="size-[18px] shrink-0 -rotate-90" aria-hidden="true">
        <circle
          cx="9"
          cy="9"
          r={RADIUS}
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          opacity="0.25"
        />
        <circle
          ref={circleRef}
          cx="9"
          cy="9"
          r={RADIUS}
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeDasharray={CIRCUMFERENCE}
          strokeDashoffset={CIRCUMFERENCE}
        />
      </svg>
      <span ref={labelRef}>
        {restingLabel}… {duration.toFixed(1)}s
      </span>
    </Button>
  )
}