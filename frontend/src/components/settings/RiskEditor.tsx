import { useEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent } from 'react'
import { RotateCcw } from 'lucide-react'
import { gsap, prefersReducedMotion } from '@/lib/gsap'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { Button } from '@/components/ui/button'
import { DEFAULT_RISK_CONFIG, STRATEGY_METHODS, type RiskConfig, type StrategyMethod } from '@/api/contract'
import { useAppStore } from '@/store/app'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { toast } from 'sonner'

/** The editable numeric fields rendered as number inputs (Phase 5 additive
 *  knobs are optional/nullable and edited elsewhere, so they are excluded). */
type NumericRiskKey =
  | 'riskPerTradePct'
  | 'dailyLossCapPct'
  | 'drawdownGatePct'
  | 'coolingOffHours'
  | 'sameDirectionLossCooldownMinutes'
  | 'openRiskCapPct'
  | 'kellyFraction'
  | 'maxPositionPct'

interface FieldSpec<K extends NumericRiskKey> {
  key: K
  label: string
  caption: string
  suffix?: string
  /** Inclusive upper bound mirrored from the backend contract (else unbounded). */
  max?: number
}

const FIELDS: FieldSpec<NumericRiskKey>[] = [
  {
    key: 'riskPerTradePct',
    label: 'Risk per trade',
    caption: '% of equity risked on each position',
    suffix: '%',
    max: 100,
  },
  {
    key: 'dailyLossCapPct',
    label: 'Daily loss cap',
    caption: 'Trading halts for the day when breached',
    suffix: '%',
    max: 100,
  },
  {
    key: 'drawdownGatePct',
    label: 'Drawdown gate',
    caption: 'Triggers a 24h cooling-off + manual review',
    suffix: '%',
    max: 100,
  },
  {
    key: 'coolingOffHours',
    label: 'Cooling-off period',
    caption: 'Hours paused after the drawdown gate trips',
    suffix: 'h',
  },
  {
    key: 'sameDirectionLossCooldownMinutes',
    label: 'Post-loss cooldown',
    caption: 'Block same-direction entries after a losing trade',
    suffix: 'm',
    max: 120,
  },
  {
    key: 'openRiskCapPct',
    label: 'Total open risk cap',
    caption: 'Sum of open risk across concurrent positions',
    suffix: '%',
    max: 100,
  },
  {
    key: 'kellyFraction',
    label: 'Kelly fraction',
    caption: 'Fractional Kelly adjustment, capped by risk per trade',
    max: 1,
  },
  {
    key: 'maxPositionPct',
    label: 'Max position size',
    caption: 'Hard cap on single position size as % of equity',
    suffix: '%',
    max: 200,
  },
]

/** Human labels for the strategy-method enum. */
const METHOD_LABELS: Record<StrategyMethod, string> = {
  multi_agent: 'Multi-agent',
  forecaster_only: 'Forecaster only',
  detector_only: 'Detector only',
  fixed_fusion: 'Fixed fusion',
}

/** Numeric field row: label + caption + mono number input + differs-dot. */
function NumberField<K extends NumericRiskKey>({
  spec,
  value,
  onChange,
  differs,
}: {
  spec: FieldSpec<K>
  value: number
  onChange: (v: number) => void
  differs: boolean
}) {
  const [draft, setDraft] = useState<string>(String(value))
  const focusedRef = useRef(false)

  // Keep the draft in sync when the config changes externally (e.g. reset),
  // but never while the user is editing this input.
  useEffect(() => {
    if (!focusedRef.current && draft !== String(value)) {
      setDraft(String(value))
    }
  }, [draft, value])

  const commit = () => {
    const parsed = Number(draft)
    if (
      Number.isFinite(parsed) &&
      parsed >= 0 &&
      (spec.max === undefined || parsed <= spec.max)
    ) {
      onChange(parsed)
    } else {
      setDraft(String(value))
    }
  }

  return (
    <div className="flex items-center gap-3 sm:grid sm:grid-cols-[minmax(0,1fr)_120px] sm:gap-4">
      <div className="min-w-0">
        <Label className="text-[13px]">
          {spec.label}
          {differs ? (
            <span
              aria-label="differs from default"
              className="ml-1 inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full bg-foreground/50"
            />
          ) : null}
        </Label>
        <p className="mt-1 truncate text-xs text-muted-foreground">{spec.caption}</p>
      </div>
      <div className="relative shrink-0">
        <Input
          value={draft}
          inputMode="decimal"
          onFocus={() => (focusedRef.current = true)}
          onBlur={() => {
            focusedRef.current = false
            commit()
          }}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e: ReactKeyboardEvent<HTMLInputElement>) => {
            if (e.key === 'Enter') commit()
          }}
          className="h-8 w-28 bg-background pr-7 text-right font-mono text-[13px] tabular-nums"
          aria-label={spec.label}
        />
        {spec.suffix ? (
          <span className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 text-xs text-muted-foreground">
            {spec.suffix}
          </span>
        ) : null}
      </div>
    </div>
  )
}

interface RiskEditorProps {
  config: RiskConfig
}

export function RiskEditor({ config }: RiskEditorProps) {
  const [draft, setDraft] = useState<RiskConfig>(config)
  const [reason, setReason] = useState('')
  const [saving, setSaving] = useState(false)
  const cardRef = useRef<HTMLDivElement>(null)
  const saveRiskConfig = useAppStore((s) => s.saveRiskConfig)

  // Re-seed the draft whenever a fresh config arrives (initial load or a save
  // committed elsewhere — e.g. the version log after this card's own save).
  const [seededConfig, setSeededConfig] = useState(config)
  if (config !== seededConfig) {
    setSeededConfig(config)
    setDraft(config)
  }

  const dirty = useMemo(() => {
    return FIELDS.some((f) => draft[f.key] !== config[f.key]) ||
      draft.trailingStopEnabled !== config.trailingStopEnabled ||
      draft.strategyMethod !== config.strategyMethod ||
      draft.exitJudgeMode !== config.exitJudgeMode
  }, [draft, config])

  const defaultsDirty = useMemo(() => {
    return FIELDS.some((f) => draft[f.key] !== DEFAULT_RISK_CONFIG[f.key]) ||
      draft.trailingStopEnabled !== DEFAULT_RISK_CONFIG.trailingStopEnabled ||
      draft.strategyMethod !== DEFAULT_RISK_CONFIG.strategyMethod ||
      draft.exitJudgeMode !== DEFAULT_RISK_CONFIG.exitJudgeMode
  }, [draft])

  const setField = (key: NumericRiskKey, v: number) => setDraft({ ...draft, [key]: v })

  const pulse = () => {
    if (prefersReducedMotion() || !cardRef.current) return
    gsap.fromTo(
      cardRef.current,
      { scale: 1 },
      { scale: 1.02, duration: 0.14, yoyo: true, repeat: 1, ease: 'power2.inOut' },
    )
  }

  const handleSave = async () => {
    if (!dirty || saving) return
    setSaving(true)
    try {
      const version = await saveRiskConfig(draft, reason.trim())
      if (!version) return
      setReason('')
      toast.success(`Configuration saved — v${version.id}`)
      pulse()
    } finally {
      setSaving(false)
    }
  }

  return (
    <div ref={cardRef} className="flex flex-col gap-6">
      <div className="flex flex-col gap-5">
        {FIELDS.map((spec) => (
          <NumberField
            key={spec.key}
            spec={spec}
            value={draft[spec.key]}
            onChange={(v) => setField(spec.key, v)}
            differs={draft[spec.key] !== DEFAULT_RISK_CONFIG[spec.key]}
          />
        ))}

        {/* Trailing stop — boolean switch */}
        <div className="flex items-center justify-between gap-3 sm:grid sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-4">
          <div className="min-w-0">
            <Label className="text-[13px]">
              Trailing stop
              {draft.trailingStopEnabled !== DEFAULT_RISK_CONFIG.trailingStopEnabled ? (
                <span
                  aria-label="differs from default"
                  className="ml-1 inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full bg-foreground/50"
                />
              ) : null}
            </Label>
            <p className="mt-1 truncate text-xs text-muted-foreground">ATR-based trailing stop</p>
          </div>
          <Switch
            checked={draft.trailingStopEnabled}
            onCheckedChange={(v) => setDraft({ ...draft, trailingStopEnabled: v })}
            aria-label="Trailing stop"
          />
        </div>

        {/* Strategy method — enum select. Resolved per setup: edits apply to the
            next trade, no restart required. */}
        <div className="flex items-center justify-between gap-3 sm:grid sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-4">
          <div className="min-w-0">
            <Label className="text-[13px]">
              Strategy method
              {draft.strategyMethod !== DEFAULT_RISK_CONFIG.strategyMethod ? (
                <span
                  aria-label="differs from default"
                  className="ml-1 inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full bg-foreground/50"
                />
              ) : null}
            </Label>
            <p className="mt-1 truncate text-xs text-muted-foreground">
              Applies to the next setup (no restart)
            </p>
          </div>
          <Select
            value={draft.strategyMethod}
            onValueChange={(v) => setDraft({ ...draft, strategyMethod: v as StrategyMethod })}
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
        </div>

        {draft.strategyMethod === 'detector_only' || draft.exitJudgeMode !== 'off' ? (
          <div className="flex items-center justify-between gap-3 sm:grid sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-4">
            <div className="min-w-0">
              <Label className="text-[13px]">
                Jev exit judge
                {draft.exitJudgeMode !== DEFAULT_RISK_CONFIG.exitJudgeMode ? (
                  <span
                    aria-label="differs from default"
                    className="ml-1 inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full bg-foreground/50"
                  />
                ) : null}
              </Label>
              <p className="mt-1 truncate text-xs text-muted-foreground">
                Bounded close / hold / extend; never changes SL, TP, or size
              </p>
            </div>
            <Select
              value={draft.exitJudgeMode}
              onValueChange={(v) =>
                setDraft({
                  ...draft,
                  exitJudgeMode: v as 'off' | 'shadow' | 'live',
                })
              }
            >
              <SelectTrigger size="sm" aria-label="Jev exit judge" className="w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="off">Off</SelectItem>
                <SelectItem value="shadow">Shadow (log only)</SelectItem>
                <SelectItem value="live">Live (bounded)</SelectItem>
              </SelectContent>
            </Select>
          </div>
        ) : null}
      </div>

      {dirty ? (
        <div
          role="status"
          className="flex items-center gap-2 rounded-lg border border-foreground/15 bg-muted/60 px-3 py-2 text-xs text-muted-foreground"
        >
          <span className="size-1.5 shrink-0 rounded-full bg-foreground/50" />
          Unsaved changes — leaving this view with unsaved edits discards them.
        </div>
      ) : null}

      <div className="flex flex-col gap-3">
        <Input
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          placeholder="Reason for change (optional)"
          className="h-8"
          aria-label="Reason for change"
        />
        <div className="flex items-center gap-2">
          <Button
            variant="ghost"
            size="sm"
            className="h-8 gap-1.5 text-xs"
            onClick={() => setDraft({ ...DEFAULT_RISK_CONFIG })}
            disabled={!defaultsDirty || saving}
          >
            <RotateCcw className="size-3.5" strokeWidth={1.5} />
            Reset to defaults
          </Button>
          <Button
            size="sm"
            className="h-8"
            onClick={() => void handleSave()}
            disabled={!dirty || saving}
          >
            Save changes
          </Button>
        </div>
      </div>
    </div>
  )
}
