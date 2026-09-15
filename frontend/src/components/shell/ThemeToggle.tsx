import { useRef } from 'react'
import { Moon, Sun } from 'lucide-react'
import { gsap, prefersReducedMotion, useGSAP } from '@/lib/gsap'
import { useAppStore } from '@/store/app'

export function ThemeToggle() {
  const theme = useAppStore((s) => s.theme)
  const setTheme = useAppStore((s) => s.setTheme)
  const iconRef = useRef<HTMLSpanElement>(null)

  useGSAP(
    () => {
      if (prefersReducedMotion()) return
      gsap.fromTo(
        iconRef.current,
        { opacity: 0, rotate: -90, scale: 0.6 },
        { opacity: 1, rotate: 0, scale: 1, duration: 0.35, ease: 'power3.out' },
      )
    },
    { dependencies: [theme] },
  )

  return (
    <button
      type="button"
      aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
      className="inline-flex size-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
      onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
    >
      <span ref={iconRef} className="inline-flex">
        {theme === 'dark' ? <Sun className="size-4" strokeWidth={1.5} /> : <Moon className="size-4" strokeWidth={1.5} />}
      </span>
    </button>
  )
}