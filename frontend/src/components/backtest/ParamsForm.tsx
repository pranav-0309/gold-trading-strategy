import { useState, type ReactNode, useRef } from 'react'
import { Loader2, Play, Sparkles } from 'lucide-react'
import type { BacktestParams, StrategyMethod, Timeframe, TradingSession } from '@/api/contract'
import {
  DEFAULT_RISK_CONFIG,
  STRATEGY_METHODS,
  TIMEFRAMES,
  TRADING_SESSIONS,
} from '@/api/contract'
import { cn } from '@/lib/utils'
import { gsap, prefersReducedMotion } from '@/lib/gsap'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Slider } from '@/components/ui/slider'
import { Switch } from '@/components/ui/switch'
import { SESSION_LABELS } from '@/components/audit/format'

interface ParamsFormProps {
  params: BacktestParams
  onChange: (next: BacktestParams) => void
  onRun: () => void
  running: boolean
  dateError: string | null
}

// ---------------------------------------------------------------------------
// Presets
// ---------------------------------------------------------------------------

interface Preset {
  id: 'default' | 'aggressive' | 'conservative'
  label: string
  apply: (p: BacktestParams) => BacktestParams
}

const PRESETS: Preset[] = [
  {
    id: 'default',
    label: 'Default v1',
    apply: (p) => ({
      ...p,
      riskPct: DEFAULT_RISK_CONFIG.riskPerTradePct,
      kellyFraction: DEFAULT_RISK_CONFIG.kellyFraction,
      sessionWindows: [...TRADING_SESSIONS],
      biasTimeframe: 'H4',
      entryTimeframe: 'M15',
      trailingStop: DEFAULT_RISK_CONFIG.trailingStopEnabled,
      atrPeriod: DEFAULT_RISK_CONFIG.atrPeriod,
    }),
  },
  {
    id: 'aggressive',
    label: 'Aggressive',
    apply: (p) => ({
      ...p,
      riskPct: 2,
      kellyFraction: 0.5,
      sessionWindows: [...TRADING_SESSIONS],
      trailingStop: true,
    }),
  },
  {
    id: 'conservative',
    label: 'Conservative',
    apply: (p) => ({
      ...p,
      riskPct: 0.5,
      kellyFraction: 0.15,
      sessionWindows: ['london', 'newyork'],
      trailingStop: true,
    }),
  },
]

function toTimeframe(v: string): Timeframe {
  return TIMEFRAMES.find((t) => t === v) ?? 'H4'
}

const METHOD_LABELS: Record<StrategyMethod, string> = {
  multi_agent: 'Multi-agent',
  forecaster_only: 'Forecaster only',
  detector_only: 'Detector only',
  fixed_fusion: 'Fixed fusion',
}

// ---------------------------------------------------------------------------
// Rows
// ---------------------------------------------------------------------------

function Row({ label, value, children }: { label: string; value?: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <div className="flex min-w-0 items-baseline gap-2">
        <Label className="text-xs">{label}</Label>
        {value ? (
          <span className="font-mono font-numeric text-[11px] text-muted-foreground">{value}</span>
        ) : null}
      </div>
      <div className="shrink-0">{children}</div>
    </div>
  )
}

function NumberField({
  value,
  onChange,
  min,
  max,
  suffix,
  ariaLabel,
  width = 'w-24',
}: {
  value: number
  onChange: (v: number) => void
  min: number
  max: number
  suffix?: string
  ariaLabel: string
  width?: string
}) {
  // `draft` is null unless the field is being edited, so external changes
  // (presets) always land — and a cleared field never commits NaN.
  const [draft, setDraft] = useState<string | null>(null)

  const commit = () => {
    if (draft == null) return
    const trimmed = draft.trim()
    const parsed = Number(trimmed)
    if (trimmed !== '' && Number.isFinite(parsed)) {
      onChange(Math.min(max, Math.max(min, parsed)))
    }
    setDraft(null)
  }

  return (
    <div className="relative">
      <Input
        value={draft ?? String(value)}
        inputMode="decimal"
        aria-label={ariaLabel}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === 'Enter') commit()
        }}
        className={cn(
          'h-7 bg-background text-right font-mono font-numeric text-[12px]',
          width,
          suffix ? 'pr-6' : '',
        )}
      />
      {suffix ? (
        <span className="pointer-events-none absolute top-1/2 right-2 -translate-y-1/2 text-[11px] text-muted-foreground">
          {suffix}
        </span>
      ) : null}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Form
// ---------------------------------------------------------------------------

export function ParamsForm({ params, onChange, onRun, running, dateError }: ParamsFormProps) {
  const cardRef = useRef<HTMLDivElement>(null)

  const patch = (next: Partial<BacktestParams>) => onChange({ ...params, ...next })

  const applyPreset = (preset: Preset) => {
    onChange(preset.apply(params))
    if (prefersReducedMotion() || !cardRef.current) return
    gsap.fromTo(
      cardRef.current,
      { scale: 1 },
      { scale: 1.015, duration: 0.14, yoyo: true, repeat: 1, ease: 'power2.inOut' },
    )
  }

  const toggleSession = (session: TradingSession) => {
    const active = params.sessionWindows.includes(session)
    // Prevent deselecting the last session: backend requires min_length=1 (422 otherwise).
    if (active && params.sessionWindows.length <= 1) return
    const next = active
      ? params.sessionWindows.filter((s) => s !== session)
      : TRADING_SESSIONS.filter((s) => s === session || params.sessionWindows.includes(s))
    patch({ sessionWindows: [...next] })
  }

  const sessionError =
    params.sessionWindows.length === 0 ? 'Select at least one session' : null
  const timeframeError =
    params.biasTimeframe !== 'H4' || params.entryTimeframe !== 'M15'
      ? "Only H4 bias + M15 entry is supported"
      : null
  const blocked = running || dateError != null || sessionError != null || timeframeError != null

  return (
    <div ref={cardRef}>
      <Card data-view-card>
        <CardHeader>
          <CardTitle className="font-serif">Parameters</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          {/* Presets */}
          <div className="flex flex-wrap items-center gap-1.5">
            <Sparkles strokeWidth={1.5} className="size-3.5 text-muted-foreground" />
            {PRESETS.map((preset) => (
              <Button
                key={preset.id}
                type="button"
                variant="outline"
                size="xs"
                onClick={() => applyPreset(preset)}
              >
                {preset.label}
              </Button>
            ))}
          </div>

          <div className="h-px bg-border" />

          <Row label="Risk per trade">
            <NumberField
              value={params.riskPct}
              onChange={(v) => patch({ riskPct: v })}
              min={0.1}
              max={10}
              suffix="%"
              ariaLabel="Risk per trade"
            />
          </Row>

          <Row label="Kelly fraction" value={params.kellyFraction.toFixed(2)}>
            <Slider
              value={[params.kellyFraction]}
              min={0}
              max={0.5}
              step={0.05}
              aria-label="Kelly fraction"
              className="w-32"
              onValueChange={(v) => patch({ kellyFraction: v[0] ?? params.kellyFraction })}
            />
          </Row>

          <div className="flex flex-col gap-1.5">
            <p className="text-xs text-muted-foreground">Session windows</p>
            <div className="flex flex-wrap gap-1.5">
              {TRADING_SESSIONS.map((session) => {
                const active = params.sessionWindows.includes(session)
                return (
                  <button
                    key={session}
                    type="button"
                    aria-pressed={active}
                    onClick={() => toggleSession(session)}
                    className={cn(
                      'rounded-lg border px-2 py-1 font-mono text-[11px] transition-colors',
                      active
                        ? 'border-foreground/30 bg-foreground/10 text-foreground'
                        : 'border-border text-muted-foreground hover:text-foreground',
                    )}
                  >
                    {SESSION_LABELS[session]}
                  </button>
                )
              })}
            </div>
          </div>

          <Row label="Bias TF">
            <Select
              value={params.biasTimeframe}
              onValueChange={(v) => patch({ biasTimeframe: toTimeframe(v) })}
            >
              <SelectTrigger size="sm" aria-label="Bias timeframe" className="w-20 font-mono">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {TIMEFRAMES.map((tf) => (
                  <SelectItem key={tf} value={tf} className="font-mono">
                    {tf}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Row>

          <Row label="Entry TF">
            <Select
              value={params.entryTimeframe}
              onValueChange={(v) => patch({ entryTimeframe: toTimeframe(v) })}
            >
              <SelectTrigger size="sm" aria-label="Entry timeframe" className="w-20 font-mono">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {TIMEFRAMES.map((tf) => (
                  <SelectItem key={tf} value={tf} className="font-mono">
                    {tf}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Row>

          <Row label="Trailing stop">
            <Switch
              checked={params.trailingStop}
              aria-label="Trailing stop"
              onCheckedChange={(v) => patch({ trailingStop: v })}
            />
          </Row>

          <Row label="Method">
            <Select
              value={params.method ?? 'multi_agent'}
              onValueChange={(v) => patch({ method: v as StrategyMethod })}
            >
              <SelectTrigger size="sm" aria-label="Strategy method" className="w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {STRATEGY_METHODS.map((m) => (
                  <SelectItem key={m} value={m}>
                    {METHOD_LABELS[m]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Row>

          <Row label="Auto-backfill missing history">
            <Switch
              checked={params.autoBackfill ?? true}
              aria-label="Auto-backfill missing history"
              onCheckedChange={(v) => patch({ autoBackfill: v })}
            />
          </Row>

          <div className="flex flex-col gap-1.5">
            <p className="text-xs text-muted-foreground">Date range</p>
            <div className="flex items-center gap-1.5">
              <Input
                type="date"
                value={params.dateFrom}
                aria-label="From date"
                onChange={(e) => patch({ dateFrom: e.target.value })}
                className="h-7 flex-1 bg-background font-mono text-[11px]"
              />
              <span className="text-xs text-muted-foreground">→</span>
              <Input
                type="date"
                value={params.dateTo}
                aria-label="To date"
                onChange={(e) => patch({ dateTo: e.target.value })}
                className="h-7 flex-1 bg-background font-mono text-[11px]"
              />
            </div>
          </div>

          <Row label="ATR period">
            <NumberField
              value={params.atrPeriod}
              onChange={(v) => patch({ atrPeriod: v })}
              min={2}
              max={50}
              ariaLabel="ATR period"
              width="w-20"
            />
          </Row>

          <div className="mt-1 flex flex-col gap-2">
            {dateError ? (
              <p role="alert" className="text-[11px] text-loss">
                {dateError}
              </p>
            ) : null}
            {sessionError ? (
              <p role="alert" className="text-[11px] text-loss">
                {sessionError}
              </p>
            ) : null}
            {timeframeError ? (
              <p role="alert" className="text-[11px] text-loss">
                {timeframeError}
              </p>
            ) : null}
            <Button type="button" onClick={onRun} disabled={blocked} className="h-8 w-full">
              {running ? (
                <Loader2 strokeWidth={1.5} className="animate-spin" />
              ) : (
                <Play strokeWidth={1.5} />
              )}
              {running ? 'Running…' : 'Run backtest'}
            </Button>
          </div>
        </CardContent>
      </Card>
    </div>
  )
}
