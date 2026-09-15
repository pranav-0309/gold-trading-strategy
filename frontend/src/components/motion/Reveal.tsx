import { type ReactNode, useRef } from 'react'
import { gsap, prefersReducedMotion, useGSAP } from '@/lib/gsap'

interface RevealProps {
  children: ReactNode
  delay?: number
  y?: number
  duration?: number
  className?: string
}

export function Reveal({ children, delay = 0, y = 16, duration = 0.5, className }: RevealProps) {
  const ref = useRef<HTMLDivElement>(null)

  useGSAP(
    () => {
      if (prefersReducedMotion()) {
        gsap.set(ref.current, { opacity: 1, y: 0 })
        return
      }
      gsap.fromTo(
        ref.current,
        { opacity: 0, y },
        { opacity: 1, y: 0, duration, delay, ease: 'power3.out' },
      )
    },
    { scope: ref },
  )

  return (
    <div ref={ref} className={className} style={{ opacity: prefersReducedMotion() ? undefined : 0 }}>
      {children}
    </div>
  )
}