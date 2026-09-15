/**
 * StaggerIn — GSAP stagger fade+rise for a list of children.
 * Used for tab content mount and sheet transcript rows. Reduced motion: instant.
 */
import { type ReactNode, useRef } from 'react'
import { gsap, prefersReducedMotion, useGSAP } from '@/lib/gsap'
import { cn } from '@/lib/utils'

interface StaggerInProps {
  children: ReactNode
  itemSelector?: string
  stagger?: number
  delay?: number
  className?: string
}

export function StaggerIn({
  children,
  itemSelector = ':scope > *',
  stagger = 0.04,
  delay = 0,
  className,
}: StaggerInProps) {
  const ref = useRef<HTMLDivElement>(null)

  useGSAP(
    () => {
      const el = ref.current
      if (!el) return
      const items = el.querySelectorAll(itemSelector)
      if (items.length === 0) return
      if (prefersReducedMotion()) {
        gsap.set(items, { opacity: 1, y: 0 })
        return
      }
      gsap.fromTo(
        items,
        { opacity: 0, y: 10 },
        { opacity: 1, y: 0, duration: 0.3, stagger, delay, ease: 'power2.out' },
      )
    },
    { scope: ref },
  )

  return (
    <div ref={ref} className={cn(className)}>
      {children}
    </div>
  )
}