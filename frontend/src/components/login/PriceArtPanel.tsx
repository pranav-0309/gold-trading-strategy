import { useRef, type MouseEvent as ReactMouseEvent } from 'react'
import { Activity, ChartCandlestick, TrendingUp, type LucideIcon } from 'lucide-react'
import { gsap, prefersReducedMotion, useGSAP } from '@/lib/gsap'

/**
 * Hard-crafted XAU/USD intraday silhouette (viewBox 1000x600):
 * calm Asian range -> London open momentum break -> consolidation -> NY rally to range high.
 */
const POINTS: Array<[number, number]> = [
  [0, 382], [40, 378], [80, 384], [120, 374], [160, 380], [200, 372], [240, 376], [280, 370],
  [300, 362], [320, 342], [340, 350], [360, 324], [380, 332], [400, 302], [420, 312],
  [440, 284], [460, 294], [480, 264], [500, 274], [520, 288], [540, 282], [560, 298],
  [580, 308], [600, 302], [620, 272], [640, 254], [660, 266], [680, 240], [700, 252],
  [720, 224], [740, 238], [760, 212], [780, 226], [800, 198], [820, 214], [840, 190],
  [860, 202], [880, 174], [900, 188], [920, 164], [940, 178], [960, 152], [1000, 158],
]

const PATH_D = `M${POINTS.map(([x, y]) => `${x} ${y}`).join(' L')}`

const GRID_LEVELS = [
  { y: 120, price: '2672.40' },
  { y: 210, price: '2662.20' },
  { y: 300, price: '2652.00' },
  { y: 390, price: '2641.80' },
  { y: 480, price: '2631.60' },
]

const SESSIONS = [
  { x: 150, label: 'ASIAN' },
  { x: 475, label: 'LONDON' },
  { x: 825, label: 'NEW YORK' },
]

const SESSION_BOUNDARIES = [300, 650]

type Placement = 'above' | 'below' | 'above-shift'

interface Annotation {
  x: number
  y: number
  /** 0..1 position along the dot's travel pass */
  t: number
  icon: LucideIcon
  caption: string
  placement: Placement
}

const ANNOTATIONS: Annotation[] = [
  { x: 400, y: 302, t: 0.4, icon: TrendingUp, caption: 'London open · momentum break', placement: 'above' },
  { x: 600, y: 302, t: 0.6, icon: Activity, caption: 'London pm · consolidation', placement: 'below' },
  { x: 920, y: 164, t: 0.92, icon: ChartCandlestick, caption: 'NY session · range high', placement: 'above-shift' },
]

const PLACEMENT_CLASS: Record<Placement, string> = {
  above: '-translate-x-1/2 -translate-y-full -mt-16',
  below: '-translate-x-1/2 mt-14',
  'above-shift': '-translate-x-[85%] -translate-y-full -mt-16',
}

const DRAW_DURATION = 3.2
const TRAVEL_DURATION = 2.7

export function PriceArtPanel() {
  const panelRef = useRef<HTMLDivElement>(null)
  const artLayerRef = useRef<HTMLDivElement>(null)
  const mastheadRef = useRef<HTMLDivElement>(null)
  const pathRef = useRef<SVGPathElement>(null)
  const dotRef = useRef<SVGGElement>(null)
  const parallaxRef = useRef<((nx: number, ny: number) => void) | null>(null)

  useGSAP(
    () => {
      const panel = panelRef.current
      const layer = artLayerRef.current
      const path = pathRef.current
      const dot = dotRef.current
      if (!panel || !layer || !path || !dot) return

      const reduced = prefersReducedMotion()
      const length = path.getTotalLength()
      gsap.set(path, { strokeDasharray: length, strokeDashoffset: reduced ? 0 : length })
      gsap.set(dot, { x: POINTS[0][0], y: POINTS[0][1] })

      if (reduced) return

      const annGroups = ANNOTATIONS.map((_, i) =>
        gsap.utils.toArray<SVGElement | HTMLElement>(`[data-ann="${i}"]`, panel),
      )
      const flatAnns = annGroups.flat()
      gsap.set(flatAnns, { opacity: 0 })

      const introEls = gsap.utils.toArray<HTMLElement>('[data-intro]', panel)
      if (mastheadRef.current) {
        gsap.fromTo(
          mastheadRef.current,
          { opacity: 0, y: 24 },
          { opacity: 1, y: 0, duration: 1, delay: 0.15, ease: 'power3.out' },
        )
      }
      gsap.fromTo(
        introEls,
        { opacity: 0 },
        { opacity: 1, duration: 0.9, stagger: 0.1, delay: 0.35, ease: 'power2.out' },
      )

      const qx = gsap.quickTo(layer, 'x', { duration: 0.8, ease: 'power3.out' })
      const qy = gsap.quickTo(layer, 'y', { duration: 0.8, ease: 'power3.out' })
      parallaxRef.current = (nx, ny) => {
        // ±8px shift opposite the cursor (nx/ny normalized to -0.5..0.5)
        qx(nx * -16)
        qy(ny * -16)
      }

      const progress = { v: 0 }
      const timeline = gsap.timeline({ repeat: -1, repeatDelay: 0.9 })
      timeline
        .set(path, { opacity: 1, strokeDashoffset: length }, 0)
        .set(flatAnns, { opacity: 0 }, 0)
        .to(path, { strokeDashoffset: 0, duration: DRAW_DURATION, ease: 'power2.inOut' }, 0.3)
        .to(dot, { opacity: 1, duration: 0.35 }, 0.3 + DRAW_DURATION - 0.25)
        .fromTo(
          progress,
          { v: 0 },
          {
            v: 1,
            duration: TRAVEL_DURATION,
            ease: 'power1.inOut',
            onUpdate: () => {
              const p = path.getPointAtLength(progress.v * length)
              gsap.set(dot, { x: p.x, y: p.y })
            },
          },
          0.3 + DRAW_DURATION,
        )
      annGroups.forEach((group, i) => {
        timeline.fromTo(
          group,
          { opacity: 0 },
          { opacity: 1, duration: 0.45, ease: 'power1.out' },
          0.3 + DRAW_DURATION + ANNOTATIONS[i].t * TRAVEL_DURATION,
        )
      })
      timeline
        .to({}, { duration: 1.7 })
        .to([path, dot, ...flatAnns], { opacity: 0, duration: 0.7, ease: 'power1.in' })
    },
    { scope: panelRef },
  )

  const handleMouseMove = (event: ReactMouseEvent<HTMLDivElement>) => {
    if (!parallaxRef.current || !panelRef.current) return
    const rect = panelRef.current.getBoundingClientRect()
    parallaxRef.current(
      (event.clientX - rect.left) / rect.width - 0.5,
      (event.clientY - rect.top) / rect.height - 0.5,
    )
  }

  const handleMouseLeave = () => parallaxRef.current?.(0, 0)

  return (
    <div
      ref={panelRef}
      onMouseMove={handleMouseMove}
      onMouseLeave={handleMouseLeave}
      className="relative h-full w-full overflow-hidden bg-background text-foreground select-none"
    >
      <div ref={artLayerRef} className="pointer-events-none absolute inset-0">
        <svg
          viewBox="0 0 1000 600"
          preserveAspectRatio="none"
          data-intro
          className="absolute inset-0 h-full w-full"
        >
          {GRID_LEVELS.map((g) => (
            <line
              key={g.y}
              x1={0}
              x2={1000}
              y1={g.y}
              y2={g.y}
              stroke="currentColor"
              strokeWidth={1}
              vectorEffect="non-scaling-stroke"
              className="opacity-[0.08]"
            />
          ))}
          {SESSION_BOUNDARIES.map((x) => (
            <line
              key={x}
              x1={x}
              x2={x}
              y1={110}
              y2={470}
              stroke="currentColor"
              strokeWidth={1}
              vectorEffect="non-scaling-stroke"
              className="opacity-[0.06]"
            />
          ))}
          {ANNOTATIONS.map((a, i) => (
            <g key={a.x} data-ann={i} className="hidden md:block">
              <line
                x1={a.x}
                x2={a.x}
                y1={a.placement === 'below' ? a.y + 8 : a.y - 8}
                y2={a.placement === 'below' ? a.y + 48 : a.y - 50}
                stroke="currentColor"
                strokeWidth={1}
                vectorEffect="non-scaling-stroke"
                className="opacity-40"
              />
              <circle cx={a.x} cy={a.y} r={3.5} fill="currentColor" className="opacity-80" />
            </g>
          ))}
          <path
            ref={pathRef}
            d={PATH_D}
            fill="none"
            stroke="currentColor"
            strokeWidth={1.5}
            strokeLinejoin="round"
            strokeLinecap="round"
            vectorEffect="non-scaling-stroke"
            className="opacity-90"
          />
          <g ref={dotRef} className="opacity-0">
            <circle r={9} fill="currentColor" className="opacity-15" />
            <circle r={3} fill="currentColor" />
          </g>
        </svg>

        {GRID_LEVELS.map((g) => (
          <span
            key={g.y}
            data-intro
            className="absolute right-3 font-mono text-[10px] opacity-35"
            style={{ top: `${(g.y / 6).toFixed(2)}%`, transform: 'translateY(-50%)' }}
          >
            {g.price}
          </span>
        ))}

        {SESSIONS.map((s) => (
          <span
            key={s.x}
            data-intro
            className="absolute top-[89%] font-mono text-[10px] tracking-[0.3em] whitespace-nowrap opacity-35"
            style={{ left: `${s.x / 10}%`, transform: 'translateX(-50%)' }}
          >
            {s.label}
          </span>
        ))}

        {ANNOTATIONS.map((a, i) => (
          <div
            key={a.x}
            data-ann={i}
            className={`absolute hidden w-44 flex-col items-center gap-1.5 md:flex ${PLACEMENT_CLASS[a.placement]}`}
            style={{ left: `${a.x / 10}%`, top: `${(a.y / 6).toFixed(2)}%` }}
          >
            <span className="flex size-6 items-center justify-center rounded-[5px] border border-border">
              <a.icon size={13} strokeWidth={1.5} />
            </span>
            <span className="whitespace-nowrap font-mono text-[10px] tracking-wide opacity-75">
              {a.caption}
            </span>
          </div>
        ))}
      </div>

      <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(90%_75%_at_50%_45%,transparent_58%,rgba(0,0,0,0.05)_100%)] dark:bg-[radial-gradient(90%_75%_at_50%_45%,transparent_55%,rgba(0,0,0,0.45)_100%)]" />

      <div ref={mastheadRef} className="absolute top-8 left-8 z-10 md:top-14 md:left-14">
        <h1 className="font-serif text-[clamp(3rem,6.5vw,7rem)] leading-[0.95] tracking-[-0.02em]">
          XAU/USD
        </h1>
        <div className="mt-5 h-px w-16 bg-current opacity-40" />
        <p className="mt-4 font-sans text-[11px] tracking-[0.28em] uppercase opacity-70">
          Automated Day-Trading System · Operator Console
        </p>
      </div>
    </div>
  )
}