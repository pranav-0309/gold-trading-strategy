import { useLayoutEffect, useRef, type ReactNode } from 'react'
import { gsap, prefersReducedMotion, useGSAP } from '@/lib/gsap'
import { useAppStore } from '@/store/app'

interface ViewContainerProps {
  children: ReactNode
}

/**
 * Wraps the active view and drives GSAP view transitions. Expects the view's
 * card-level content to carry `data-view-card` attributes; children with that
 * attribute rise+fade with a 40ms stagger, `[data-view-chart]` elements wipe in
 * via clip-path. Reduced motion: instant swap.
 */
export function ViewContainer({ children }: ViewContainerProps) {
  const activeView = useAppStore((s) => s.activeView)
  const containerRef = useRef<HTMLDivElement>(null)
  const initialRef = useRef(true)

  // Keep the container hidden pre-mount so the first entrance doesn't flash.
  useLayoutEffect(() => {
    if (prefersReducedMotion() || !containerRef.current) return
    gsap.set(containerRef.current, { autoAlpha: 0 })
  }, [])

  useGSAP(
    () => {
      const el = containerRef.current
      if (!el) return
      if (prefersReducedMotion()) {
        gsap.set(el, { autoAlpha: 1, y: 0 })
        gsap.set(el.querySelectorAll('[data-view-card], [data-view-chart]'), {
          clearProps: 'all',
        })
        initialRef.current = false
        return
      }

      const cards = el.querySelectorAll('[data-view-card]')
      const charts = el.querySelectorAll('[data-view-chart]')
      // Fall back to top-level children so unannotated views still stagger in.
      const targets =
        cards.length > 0
          ? cards
          : Array.from(el.children[0]?.children ?? []).filter(
              (c): c is HTMLElement => c instanceof HTMLElement,
            )

      gsap.set(el, { autoAlpha: 1, y: 0 })

      if (initialRef.current) {
        initialRef.current = false
        const tl = gsap.timeline()
        if (charts.length > 0) {
          tl.fromTo(
            charts,
            { clipPath: 'inset(0 100% 0 0)' },
            { clipPath: 'inset(0 0% 0 0)', duration: 0.5, ease: 'power3.out' },
          )
        }
        if (targets.length > 0) {
          tl.fromTo(
            targets,
            { autoAlpha: 0, y: 12 },
            {
              autoAlpha: 1,
              y: 0,
              duration: 0.22,
              stagger: 0.04,
              ease: 'power2.out',
            },
            0,
          )
        }
        return
      }

      const tl = gsap.timeline()
      // Out: old content fades/slides away, then new content (already swapped
      // by React via key change) staggers in.
      tl.fromTo(
        el,
        { autoAlpha: 0, y: 12 },
        { autoAlpha: 1, y: 0, duration: 0.22, ease: 'power2.out' },
      )
      if (charts.length > 0) {
        tl.fromTo(
          charts,
          { clipPath: 'inset(0 100% 0 0)' },
          { clipPath: 'inset(0 0% 0 0)', duration: 0.5, ease: 'power3.out' },
          0.05,
        )
      }
      if (targets.length > 0) {
        tl.fromTo(
          targets,
          { autoAlpha: 0, y: 12 },
          {
            autoAlpha: 1,
            y: 0,
            duration: 0.22,
            stagger: 0.04,
            ease: 'power2.out',
          },
          0.05,
        )
      }
    },
    { dependencies: [activeView], scope: containerRef },
  )

  return (
    <div ref={containerRef} className="h-full">
      {/* Keyed by active view so React swaps children in one commit. */}
      <div key={activeView} className="h-full">
        {children}
      </div>
    </div>
  )
}