import { useEffect, useRef, useState, type ReactNode } from 'react'
import { gsap, prefersReducedMotion } from '@/lib/gsap'

type Formatter = (value: number) => string

interface CountUpProps {
  value: number
  formatter: Formatter
  duration?: number
  className?: string
}

export function CountUp({ value, formatter, duration = 0.6, className }: CountUpProps) {
  const [display, setDisplay] = useState<ReactNode>(() => formatter(value))
  const stateRef = useRef({ proxy: { v: value }, fmt: formatter })
  const tweenRef = useRef<gsap.core.Tween | null>(null)

  useEffect(() => {
    stateRef.current.fmt = formatter
  })

  useEffect(() => {
    const { proxy } = stateRef.current
    const start = proxy.v

    const tabHidden = typeof document !== 'undefined' && document.hidden
    if (prefersReducedMotion() || tabHidden || start === value) {
      tweenRef.current?.kill()
      proxy.v = value
      setDisplay(stateRef.current.fmt(value))
      return
    }

    tweenRef.current?.kill()
    tweenRef.current = gsap.to(proxy, {
      v: value,
      duration,
      ease: 'power2.out',
      overwrite: true,
      onUpdate: () => {
        if (typeof document !== 'undefined' && document.hidden) {
          tweenRef.current?.kill()
          proxy.v = value
          setDisplay(stateRef.current.fmt(value))
          return
        }
        setDisplay(stateRef.current.fmt(proxy.v))
      },
      onComplete: () => setDisplay(stateRef.current.fmt(value)),
    })

    return () => {
      tweenRef.current?.kill()
      tweenRef.current = null
    }
  }, [value, duration])

  return <span className={`font-numeric ${className ?? ''}`}>{display}</span>
}