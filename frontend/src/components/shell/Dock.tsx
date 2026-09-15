import { useCallback, useEffect, useRef, useState } from 'react'
import { Activity, FlaskConical, Power, ScrollText, Settings2 } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { cn } from '@/lib/utils'
import { gsap, prefersReducedMotion, useGSAP } from '@/lib/gsap'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { ThemeToggle } from '@/components/shell/ThemeToggle'
import { KillSwitchDialog } from '@/components/settings/KillSwitchDialog'
import { useAppStore, type ViewId } from '@/store/app'

// ---------------------------------------------------------------------------
// Magnification constants
// ---------------------------------------------------------------------------
const MAX_SCALE = 1.6
/** Influence radius in px (~2 icon widths each side, icon = 44px). */
const INFLUENCE = 88
const MAG_DURATION = 0.18

interface ViewItem {
  id: ViewId
  label: string
  icon: LucideIcon
}

const VIEW_ITEMS: ViewItem[] = [
  { id: 'live', label: 'Live', icon: Activity },
  { id: 'backtest', label: 'Backtest', icon: FlaskConical },
  { id: 'audit', label: 'Audit', icon: ScrollText },
  { id: 'settings', label: 'Settings', icon: Settings2 },
]

/**
 * Smooth cosine falloff: 1 at dist=0, 0 at dist>=INFLUENCE.
 * Icons grow up to MAX_SCALE and lift so their base stays anchored.
 */
function falloff(dist: number): number {
  if (dist >= INFLUENCE) return 0
  const t = dist / INFLUENCE
  return 0.5 * (1 + Math.cos(Math.PI * t))
}

// ---------------------------------------------------------------------------
// Dock
// ---------------------------------------------------------------------------

export function Dock() {
  const activeView = useAppStore((s) => s.activeView)
  const setActiveView = useAppStore((s) => s.setActiveView)
  const paused = useAppStore((s) => s.systemState === 'paused')
  const [killOpen, setKillOpen] = useState(false)

  const dockRef = useRef<HTMLDivElement>(null)
  const dotRef = useRef<HTMLDivElement>(null)
  const reduced = prefersReducedMotion()

  // Per-icon quickTo tween pairs (scaleX/scaleY + y), created lazily.
  // Note: quickTo doesn't handle the `scale` shorthand — use scaleX/scaleY.
  const magnifiersRef = useRef(
    new Map<HTMLElement, { scale: (v: number) => void; y: (v: number) => void }>(),
  )
  // Resting horizontal centers of each icon (viewport coords), cached so the
  // magnification math never reads transform-affected rects (no feedback loop).
  const centersRef = useRef<Map<HTMLElement, number>>(new Map())

  const getMagnifier = useCallback((el: HTMLElement) => {
    let m = magnifiersRef.current.get(el)
    if (!m) {
      const scaleX = gsap.quickTo(el, 'scaleX', { duration: MAG_DURATION, ease: 'power3.out' })
      const scaleY = gsap.quickTo(el, 'scaleY', { duration: MAG_DURATION, ease: 'power3.out' })
      m = {
        scale: (v: number) => {
          scaleX(v)
          scaleY(v)
        },
        y: gsap.quickTo(el, 'y', { duration: MAG_DURATION, ease: 'power3.out' }),
      }
      magnifiersRef.current.set(el, m)
    }
    return m
  }, [])

  const refreshCenters = useCallback(() => {
    const dock = dockRef.current
    if (!dock) return
    const dockLeft = dock.getBoundingClientRect().left
    const icons = dock.querySelectorAll<HTMLElement>('[data-dock-item]')
    centersRef.current.clear()
    icons.forEach((icon) => {
      // offsetLeft/offsetWidth are layout values — unaffected by transforms.
      centersRef.current.set(icon, dockLeft + icon.offsetLeft + icon.offsetWidth / 2)
    })
  }, [])

  // -- kill badge pulse ---------------------------------------------------------
  useGSAP(
    () => {
      const badge = dockRef.current?.querySelector('[data-kill-badge]')
      if (!badge || !paused || prefersReducedMotion()) return
      const tween = gsap.to(badge, {
        scale: 1.35,
        opacity: 0.55,
        duration: 0.55,
        yoyo: true,
        repeat: -1,
        ease: 'sine.inOut',
      })
      return () => {
        tween.kill()
      }
    },
    { dependencies: [paused], scope: dockRef },
  )

  // -- entrance: spring-up stagger --------------------------------------------
  useGSAP(() => {
    if (reduced) return
    const items = dockRef.current?.querySelectorAll('[data-dock-item]')
    if (!items || items.length === 0) return
    gsap.fromTo(
      items,
      { y: 40, opacity: 0 },
      { y: 0, opacity: 1, duration: 0.45, stagger: 0.06, ease: 'back.out(1.7)' },
    )
  })

  // -- active dot slide ---------------------------------------------------------
  useEffect(() => {
    const dock = dockRef.current
    if (!dock || !dotRef.current) return
    const items = dock.querySelectorAll<HTMLElement>('[data-dock-item]')
    const activeEl = Array.from(items).find((el) => el.dataset.view === activeView)
    if (!activeEl) return
    const target = activeEl.offsetLeft + activeEl.offsetWidth / 2
    if (reduced) {
      gsap.set(dotRef.current, { x: target, xPercent: -50 })
    } else {
      gsap.to(dotRef.current, { x: target, xPercent: -50, duration: 0.35, ease: 'back.out(1.7)' })
    }
  }, [activeView, reduced])

  useEffect(() => {
    if (reduced) return
    window.addEventListener('resize', refreshCenters)
    return () => window.removeEventListener('resize', refreshCenters)
  }, [reduced, refreshCenters])

  // -- magnification engine ------------------------------------------------------
  const handlePointerEnter = useCallback(() => {
    refreshCenters()
  }, [refreshCenters])

  const handlePointerMove = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      if (reduced) return
      if (centersRef.current.size === 0) refreshCenters()
      const px = e.clientX
      centersRef.current.forEach((center, icon) => {
        const dist = Math.abs(px - center)
        const scale = 1 + (MAX_SCALE - 1) * falloff(dist)
        const m = getMagnifier(icon)
        m.scale(scale)
        // Lift half the growth so the icon base stays anchored (macOS effect).
        m.y(-((scale - 1) * (icon.offsetHeight / 2)))
      })
    },
    [reduced, getMagnifier, refreshCenters],
  )

  const handlePointerLeave = useCallback(() => {
    if (reduced) return
    magnifiersRef.current.forEach((m) => {
      m.scale(1)
      m.y(0)
    })
  }, [reduced])

  const killTooltip = paused ? 'Trading paused — click to resume' : 'Kill switch'

  const itemClass = cn(
    'relative flex size-11 shrink-0 origin-bottom items-center justify-center rounded-xl text-muted-foreground',
    'transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50',
  )
  const motionClass = reduced ? 'transition-transform duration-150 hover:scale-110' : 'will-change-transform'

  return (
    <TooltipProvider delayDuration={250}>
      <div className="pointer-events-none fixed inset-x-0 bottom-4 z-50 flex justify-center">
        <div
          ref={dockRef}
          role="toolbar"
          aria-label="App navigation"
          onPointerEnter={handlePointerEnter}
          onPointerMove={handlePointerMove}
          onPointerLeave={handlePointerLeave}
          className="pointer-events-auto relative flex items-center gap-1 rounded-2xl border bg-background/70 px-2 pb-1.5 pt-2 shadow-sm backdrop-blur-xl"
        >
          {/* active-view indicator dot (slides between items) */}
          <div
            ref={dotRef}
            aria-hidden
            className="absolute bottom-0.5 left-0 size-1 rounded-full bg-foreground"
          />

          {VIEW_ITEMS.map((item) => (
            <Tooltip key={item.id}>
              <TooltipTrigger asChild>
                <button
                  type="button"
                  aria-label={item.label}
                  aria-current={activeView === item.id ? 'page' : undefined}
                  data-dock-item=""
                  data-view={item.id}
                  onClick={() => setActiveView(item.id)}
                  className={cn(
                    itemClass,
                    motionClass,
                    activeView === item.id && 'text-foreground',
                  )}
                >
                  <item.icon className="size-5" strokeWidth={1.5} />
                </button>
              </TooltipTrigger>
              <TooltipContent side="top">{item.label}</TooltipContent>
            </Tooltip>
          ))}

          <div className="mx-1 h-8 w-px shrink-0 self-center bg-border" />

          <Tooltip>
            <TooltipTrigger asChild>
              <button
                type="button"
                aria-label={killTooltip}
                data-dock-item=""
                onClick={() => setKillOpen(true)}
                className={cn(itemClass, motionClass, 'relative')}
              >
                <Power className="size-5" strokeWidth={1.5} />
                {paused ? (
                  <span
                    data-kill-badge
                    className="absolute right-1.5 top-1.5 size-2 rounded-full bg-loss ring-2 ring-background"
                  />
                ) : null}
              </button>
            </TooltipTrigger>
            <TooltipContent side="top">{killTooltip}</TooltipContent>
          </Tooltip>

          <Tooltip>
            <TooltipTrigger asChild>
              <span
                data-dock-item=""
                data-view="theme"
                className={cn(itemClass, motionClass)}
              >
                <ThemeToggle />
              </span>
            </TooltipTrigger>
            <TooltipContent side="top">Toggle theme</TooltipContent>
          </Tooltip>
        </div>
      </div>

      <KillSwitchDialog open={killOpen} onOpenChange={setKillOpen} />
    </TooltipProvider>
  )
}