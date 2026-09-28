import { useRef } from 'react'
import { History } from 'lucide-react'
import type { ConfigDiff, ConfigVersion } from '@/api/contract'
import { gsap, prefersReducedMotion, useGSAP } from '@/lib/gsap'
import { cn } from '@/lib/utils'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Skeleton } from '@/components/ui/skeleton'
import { EmptyState } from '@/components/audit/bits'

const PARAM_LABELS: Record<string, string> = {
  riskPerTradePct: 'Risk / trade',
  dailyLossCapPct: 'Daily loss cap',
  drawdownGatePct: 'Drawdown gate',
  coolingOffHours: 'Cooling-off',
  openRiskCapPct: 'Open risk cap',
  kellyFraction: 'Kelly fraction',
  trailingStopEnabled: 'Trailing stop',
  atrPeriod: 'ATR period',
  maxPositionPct: 'Max position',
  strategyMethod: 'Strategy method',
}

function formatTs(ms: number): string {
  const d = new Date(ms)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())} GMT`
}

function DiffChip({ diff }: { diff: ConfigDiff }) {
  const label = PARAM_LABELS[diff.param] ?? diff.param
  return (
    <span
      className={cn(
        'inline-flex max-w-full items-baseline gap-1.5 rounded-md border px-1.5 py-0.5',
        'font-mono text-[11px] leading-none whitespace-nowrap',
      )}
    >
      <span className="text-muted-foreground">{label}</span>
      <span className="text-muted-foreground">{String(diff.from)}</span>
      <span aria-hidden>→</span>
      <span className="text-foreground">{String(diff.to)}</span>
    </span>
  )
}

interface VersionLogProps {
  versions: ConfigVersion[]
  loading: boolean
}

/**
 * Version log — newest first (the store prepends server-minted versions).
 * Display-only: diff params render opaquely, never mapped to form fields.
 * When the newest version id changes, the first row slides in with a GSAP
 * tween; the rest stay put.
 */
export function VersionLog({ versions, loading }: VersionLogProps) {
  const tbodyRef = useRef<HTMLTableSectionElement>(null)
  const newestIdRef = useRef<string | null>(null)

  useGSAP(
    () => {
      const newest = versions[0]
      if (!newest || prefersReducedMotion()) return
      const isNew = newestIdRef.current !== null && newestIdRef.current !== newest.id
      newestIdRef.current = newest.id
      if (!isNew) return
      const row = tbodyRef.current?.rows[0]
      if (!row) return
      gsap.fromTo(
        row,
        { x: -18, autoAlpha: 0 },
        { x: 0, autoAlpha: 1, duration: 0.45, ease: 'power3.out' },
      )
    },
    { dependencies: [versions], scope: tbodyRef },
  )

  if (loading) {
    return (
      <div className="flex flex-col gap-2">
        {Array.from({ length: 5 }).map((_, i) => (
          <Skeleton key={i} className="h-9 w-full" />
        ))}
      </div>
    )
  }

  if (versions.length === 0) {
    return <EmptyState icon={History} title="No configuration changes yet" />
  }

  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead className="text-xs">Timestamp</TableHead>
          <TableHead className="text-xs">Version</TableHead>
          <TableHead className="text-xs">Changes</TableHead>
          <TableHead className="text-xs">Reason</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody ref={tbodyRef}>
        {versions.map((v) => (
          <TableRow key={v.id}>
            <TableCell className="font-mono text-[11px] whitespace-nowrap text-muted-foreground">
              {formatTs(v.changedAt)}
            </TableCell>
            <TableCell className="font-mono text-[11px]">{v.id}</TableCell>
            <TableCell>
              <span className="flex max-w-md flex-wrap gap-1.5">
                {v.diffs.map((d, i) => (
                  <DiffChip key={`${v.id}-${i}`} diff={d} />
                ))}
              </span>
            </TableCell>
            <TableCell className="max-w-48 truncate text-xs text-muted-foreground">
              {v.reason}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}