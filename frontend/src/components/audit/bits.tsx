/**
 * Audit view shared bits — badges, agent metadata, filter select, skeletons.
 */
import type { ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import {
  ArrowDownRight,
  ArrowUpRight,
  BrainCircuit,
  ChartLine,
  CloudOff,
  Minus,
  Newspaper,
  Scale,
  ShieldCheck,
  TrendingDown,
  TrendingUp,
} from 'lucide-react'
import type { AgentName, AgentRun, Trade } from '@/api/contract'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { OUTCOME_LABELS, RUN_OUTCOME_LABELS, fmtR } from './format'

// ---------------------------------------------------------------------------
// Direction
// ---------------------------------------------------------------------------

export function DirectionBadge({ direction }: { direction: Trade['direction'] }) {
  const long = direction === 'long'
  const Icon = long ? ArrowUpRight : ArrowDownRight
  return (
    <Badge variant="outline" className="gap-1 font-mono text-[11px]">
      <Icon strokeWidth={1.5} />
      {long ? 'Long' : 'Short'}
    </Badge>
  )
}

/** Compact directional arrow without a badge (dense table cells). */
export function DirectionArrow({ direction }: { direction: Trade['direction'] }) {
  const Icon = direction === 'long' ? ArrowUpRight : ArrowDownRight
  return <Icon strokeWidth={1.5} className="size-3.5 shrink-0 text-muted-foreground" />
}

// ---------------------------------------------------------------------------
// Outcome badges (semantic colors allowed here per the design language)
// ---------------------------------------------------------------------------

export function OutcomeBadge({ outcome }: { outcome: Trade['outcome'] }) {
  const tone =
    outcome === 'win'
      ? 'text-profit border-profit/40'
      : outcome === 'loss'
        ? 'text-loss border-loss/40'
        : 'text-muted-foreground border-border'
  return (
    <Badge variant="outline" className={cn('text-[11px]', tone)}>
      {OUTCOME_LABELS[outcome]}
    </Badge>
  )
}

export function RunOutcomeBadge({ outcome }: { outcome: AgentRun['outcome'] }) {
  return (
    <Badge
      variant="outline"
      className={cn(
        'gap-1.5 text-[11px]',
        outcome === 'trade' && 'text-profit border-profit/40',
        outcome === 'veto' && 'text-loss border-loss/40',
        outcome === 'pass' && 'text-muted-foreground',
      )}
    >
      <span
        className={cn(
          'size-1.5 shrink-0 rounded-full',
          outcome === 'trade' && 'bg-profit',
          outcome === 'veto' && 'bg-loss',
          outcome === 'pass' && 'bg-foreground/40',
        )}
      />
      {RUN_OUTCOME_LABELS[outcome]}
    </Badge>
  )
}

export function BiasBadge({ bias }: { bias: 'bullish' | 'bearish' | 'neutral' }) {
  if (bias === 'neutral') {
    return (
      <Badge variant="outline" className="gap-1 text-[11px] text-muted-foreground">
        <Minus strokeWidth={1.5} />
        Neutral
      </Badge>
    )
  }
  const Icon = bias === 'bullish' ? TrendingUp : TrendingDown
  return (
    <Badge
      variant="outline"
      className={cn(
        'gap-1 text-[11px]',
        bias === 'bullish' ? 'text-profit border-profit/40' : 'text-loss border-loss/40',
      )}
    >
      <Icon strokeWidth={1.5} />
      {bias === 'bullish' ? 'Bullish' : 'Bearish'}
    </Badge>
  )
}

// ---------------------------------------------------------------------------
// Agent metadata (5-role pipeline)
// ---------------------------------------------------------------------------

export interface AgentMeta {
  icon: LucideIcon
  label: string
  role: string
}

// eslint-disable-next-line react/only-export-components -- static agent metadata shared by the audit components in this file
export const AGENT_META: Record<AgentName, AgentMeta> = {
  technical: { icon: ChartLine, label: 'Technical', role: 'Structure & momentum' },
  forecast: { icon: BrainCircuit, label: 'Forecast', role: 'TimesFM quantiles' },
  macro: { icon: Newspaper, label: 'Macro', role: 'News & calendar' },
  trader: { icon: Scale, label: 'Trader', role: 'Decision & sizing' },
  risk: { icon: ShieldCheck, label: 'Risk', role: 'Gate check' },
}

// ---------------------------------------------------------------------------
// Skeletons
// ---------------------------------------------------------------------------

export function TableSkeleton({ rows = 8 }: { rows?: number }) {
  return (
    <div className="space-y-2 p-2">
      {Array.from({ length: rows }).map((_, i) => (
        <div key={i} className="flex items-center gap-4">
          <Skeleton className="h-6 flex-1" />
          <Skeleton className="h-6 w-16" />
          <Skeleton className="hidden h-6 w-16 sm:block" />
          <Skeleton className="hidden h-6 w-16 md:block" />
          <Skeleton className="hidden h-6 w-20 lg:block" />
          <Skeleton className="h-6 w-14" />
        </div>
      ))}
    </div>
  )
}

export function SheetSkeleton() {
  return (
    <div className="flex h-full flex-col gap-5 p-6">
      <Skeleton className="h-8 w-2/3" />
      <Skeleton className="h-5 w-1/3" />
      <Skeleton className="h-40 w-full" />
      <div className="space-y-3">
        {Array.from({ length: 5 }).map((_, i) => (
          <Skeleton key={i} className="h-16 w-full" />
        ))}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Empty state
// ---------------------------------------------------------------------------

export function EmptyState({
  icon: Icon,
  title,
  hint,
  action,
}: {
  icon: LucideIcon
  title: string
  hint?: string
  action?: ReactNode
}) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 py-16 text-center">
      <Icon strokeWidth={1.5} className="size-8 text-muted-foreground/60" />
      <p className="text-sm text-muted-foreground">{title}</p>
      {hint ? <p className="text-xs text-muted-foreground/70">{hint}</p> : null}
      {action ? <div className="mt-2">{action}</div> : null}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Result count / R summary
// ---------------------------------------------------------------------------

export function ResultCount({ count, label }: { count: number; label: string }) {
  return (
    <p className="px-2 pb-1 text-xs text-muted-foreground">
      <span className="font-numeric text-foreground">{count}</span> {label}
    </p>
  )
}

/** Inline load-failure state with a retry — used by the top-level view fetches. */
export function ErrorState({ label, onRetry }: { label: string; onRetry: () => void }) {
  return (
    <EmptyState
      icon={CloudOff}
      title={`Couldn't load ${label}`}
      hint="The request failed — check the connection and try again"
      action={
        <Button variant="outline" size="sm" onClick={onRetry}>
          Retry
        </Button>
      }
    />
  )
}

export function RChip({ r }: { r: number }) {
  return (
    <span
      className={cn(
        'font-numeric font-mono text-xs',
        r > 0.05 ? 'text-profit' : r < -0.05 ? 'text-loss' : 'text-muted-foreground',
      )}
    >
      {fmtR(r)}
    </span>
  )
}