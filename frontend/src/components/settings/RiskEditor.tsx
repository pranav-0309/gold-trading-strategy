import { useEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent } from 'react'
import { RotateCcw } from 'lucide-react'
import { gsap, prefersReducedMotion } from '@/lib/gsap'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { Button } from '@/components/ui/button'
import { Separator } from '@/components/ui/separator'
import { DEFAULT_RISK_CONFIG, STRATEGY_METHODS, type RiskConfig, type SessionTransitionConfig, type StrategyMethod } from '@/api/contract'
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

/** Session-transition numeric row — same look as NumberField, plus nullable
 *  support: an empty input commits null (take-profit "time exit only"). */
function StNumberRow({
  label,
  caption,
  value,
  onChange,
  differs,
  max,
  nullable,
  suffix,
  minExclusive,
}: {
  label: string
  caption: string
  value: number | null
  onChange: (v: number | null) => void
  differs: boolean
  max?: number
  nullable?: boolean
  suffix?: string
  /** Backend requires strictly greater than this (e.g. slAtrMultiple > 0.1). */
  minExclusive?: number
}) {
  const [text, setText] = useState(value === null ? '' : String(value))
  const focusedRef = useRef(false)

  // Keep the text in sync on external changes (reset, re-seed), but never
  // while the user is editing this input.
  useEffect(() => {
    const next = value === null ? '' : String(value)
    if (!focusedRef.current && text !== next) {
      setText(next)
    }
  }, [text, value])

  const commit = () => {
    const raw = text.trim()
    if (raw === '') {
      if (nullable) {
        onChange(null)
      } else {
        setText(value === null ? '' : String(value))
      }
      return
    }
    const parsed = Number(raw)
    const valid =
      Number.isFinite(parsed) &&
      (nullable
        ? parsed > 0
        : minExclusive !== undefined
          ? parsed > minExclusive
          : parsed >= 0) &&
      (max === undefined || parsed <= max)
    if (valid) {
      onChange(parsed)
    } else {
      setText(value === null ? '' : String(value)) // invalid/negative: revert
    }
  }

  return (
    <div className="flex items-center gap-3 sm:grid sm:grid-cols-[minmax(0,1fr)_120px] sm:gap-4">
      <div className="min-w-0">
        <Label className="text-[13px]">
          {label}
          {differs ? (
            <span
              aria-label="differs from default"
              className="ml-1 inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full bg-foreground/50"
            />
          ) : null}
        </Label>
        <p className="mt-1 text-xs text-muted-foreground">{caption}</p>
      </div>
      <div className="relative shrink-0">
        <Input
          value={text}
          inputMode="decimal"
          onFocus={() => (focusedRef.current = true)}
          onBlur={() => {
            focusedRef.current = false
            commit()
          }}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e: ReactKeyboardEvent<HTMLInputElement>) => {
            if (e.key === 'Enter') commit()
          }}
          className="h-8 w-28 bg-background pr-7 text-right font-mono text-[13px] tabular-nums"
          aria-label={label}
        />
        {suffix ? (
          <span className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 text-xs text-muted-foreground">
            {suffix}
          </span>
        ) : null}
      </div>
    </div>
  )
}

/** Entry + 10 minutes for the summary line ("06:30" → "06:40"); wraps past
 *  midnight harmlessly and yields "—" for a malformed clock string. */
function signalTime(hhmm: string): string {
  const [h, m] = hhmm.split(':').map((v) => Number.parseInt(v, 10))
  if (!Number.isFinite(h) || !Number.isFinite(m)) return '—'
  const t = ((h * 60 + m + 10) % 1440 + 1440) % 1440
  return `${String(Math.floor(t / 60)).padStart(2, '0')}:${String(t % 60).padStart(2, '0')}`
}

/** Parse "HH:MM" into minutes-of-day; null when malformed or out of range. */
function hhmmToMinutes(hhmm: string): number | null {
  const match = /^(\d{2}):(\d{2})$/.exec(hhmm.trim())
  if (!match) return null
  const h = Number(match[1])
  const m = Number(match[2])
  if (h > 23 || m > 59) return null
  return h * 60 + m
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

  // Session-transition block: immutable nested update into the same draft, so
  // the single Save button below persists everything. Merged over the known
  // defaults so an older backend's partial/absent block (version skew) still
  // renders and compares field-by-field.
  const st = useMemo(
    () => ({ ...DEFAULT_RISK_CONFIG.sessionTransition, ...draft.sessionTransition }),
    [draft.sessionTransition],
  )
  const setSt = (patch: Partial<SessionTransitionConfig>) => {
    const base = { ...DEFAULT_RISK_CONFIG.sessionTransition, ...draft.sessionTransition }
    setDraft({ ...draft, sessionTransition: { ...base, ...patch } })
  }

  const dirty = useMemo(() => {
    return FIELDS.some((f) => draft[f.key] !== config[f.key]) ||
      draft.trailingStopEnabled !== config.trailingStopEnabled ||
      draft.allowLongs !== config.allowLongs ||
      draft.counterTrendEnabled !== config.counterTrendEnabled ||
      draft.strategyMethod !== config.strategyMethod ||
      draft.exitJudgeMode !== config.exitJudgeMode ||
      // Compare by key, never by JSON key order: the backend emits the ST fields
      // in a different order than the UI defaults, which made every load dirty.
      Object.keys(config.sessionTransition).some((key) => {
        const k = key as keyof SessionTransitionConfig
        return st[k] !== config.sessionTransition[k]
      })
  }, [draft, config, st])

  const defaultsDirty = useMemo(() => {
    return FIELDS.some((f) => draft[f.key] !== DEFAULT_RISK_CONFIG[f.key]) ||
      draft.trailingStopEnabled !== DEFAULT_RISK_CONFIG.trailingStopEnabled ||
      draft.allowLongs !== DEFAULT_RISK_CONFIG.allowLongs ||
      draft.counterTrendEnabled !== DEFAULT_RISK_CONFIG.counterTrendEnabled ||
      draft.strategyMethod !== DEFAULT_RISK_CONFIG.strategyMethod ||
      draft.exitJudgeMode !== DEFAULT_RISK_CONFIG.exitJudgeMode ||
      JSON.stringify(st) !== JSON.stringify(DEFAULT_RISK_CONFIG.sessionTransition)
  }, [draft, st])

  const setField = (key: NumericRiskKey, v: number) => setDraft({ ...draft, [key]: v })

  // Cross-field time guard: the session windows must sit inside tradable bars.
  const stError = useMemo(() => {
    const entry = hhmmToMinutes(st.entryTimeBroker)
    const exit = hhmmToMinutes(st.exitTimeBroker)
    if (entry === null || exit === null) return 'Times must be HH:MM (00:00–23:59)'
    if (entry < 60) return 'Entry must be at or after 01:00 broker (no bars in the 00:00–01:00 break)'
    if (exit <= entry + 10) return 'Close must be at least 10 minutes after the entry time'
    return null
  }, [st.entryTimeBroker, st.exitTimeBroker])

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

        {/* Long book — boolean switch */}
        <div className="flex items-center justify-between gap-3 sm:grid sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-4">
          <div className="min-w-0">
            <Label className="text-[13px]">
              Allow long entries
              {draft.allowLongs !== DEFAULT_RISK_CONFIG.allowLongs ? (
                <span
                  aria-label="differs from default"
                  className="ml-1 inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full bg-foreground/50"
                />
              ) : null}
            </Label>
            <p className="mt-1 truncate text-xs text-muted-foreground">
              Long-bias entries only · next M15 scan, no restart
            </p>
          </div>
          <Switch
            checked={draft.allowLongs}
            onCheckedChange={(v) => setDraft({ ...draft, allowLongs: v })}
            aria-label="Allow long entries"
          />
        </div>

        {/* Counter-trend path — boolean switch */}
        <div className="flex items-center justify-between gap-3 sm:grid sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-4">
          <div className="min-w-0">
            <Label className="text-[13px]">
              Counter-trend entries
              {draft.counterTrendEnabled !== DEFAULT_RISK_CONFIG.counterTrendEnabled ? (
                <span
                  aria-label="differs from default"
                  className="ml-1 inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full bg-foreground/50"
                />
              ) : null}
            </Label>
            <p className="mt-1 truncate text-xs text-muted-foreground">
              Fade a trend after its extreme stalls · next M15 scan
            </p>
          </div>
          <Switch
            checked={draft.counterTrendEnabled}
            onCheckedChange={(v) => setDraft({ ...draft, counterTrendEnabled: v })}
            aria-label="Counter-trend entries"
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

      {/* Session-transition strategy — an additive block on the
          same draft; the single Save button below persists everything. */}
      <Separator />

      <section className="flex flex-col gap-5">
        <div>
          <h3 className="font-serif text-base">Session transition</h3>
          <p className="mt-1 text-xs text-muted-foreground">
            Opt-in second strategy: one momentum trade in the 10 minutes after the
            entry time, on its own position slot.
          </p>
        </div>

        {/* Enable strategy — boolean switch */}
        <div className="flex items-center justify-between gap-3 sm:grid sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-4">
          <div className="min-w-0">
            <Label className="text-[13px]">
              Enable strategy
              {st.enabled !== DEFAULT_RISK_CONFIG.sessionTransition.enabled ? (
                <span
                  aria-label="differs from default"
                  className="ml-1 inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full bg-foreground/50"
                />
              ) : null}
            </Label>
            <p className="mt-1 truncate text-xs text-muted-foreground">
              Default off; own position slot
            </p>
          </div>
          <Switch
            checked={st.enabled}
            onCheckedChange={(v) => setSt({ enabled: v })}
            aria-label="Enable strategy"
          />
        </div>

        {/* Entry time — broker server clock */}
        <div className="flex items-center gap-3 sm:grid sm:grid-cols-[minmax(0,1fr)_120px] sm:gap-4">
          <div className="min-w-0">
            <Label className="text-[13px]">
              Entry time
              {st.entryTimeBroker !== DEFAULT_RISK_CONFIG.sessionTransition.entryTimeBroker ? (
                <span
                  aria-label="differs from default"
                  className="ml-1 inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full bg-foreground/50"
                />
              ) : null}
            </Label>
            <p className="mt-1 text-xs text-muted-foreground">
              Broker server clock (UTC+3 in US summer, UTC+2 in US winter) —
              08:30 broker is 05:30 UTC in summer and 06:30 UTC in winter.
            </p>
          </div>
          <div className="shrink-0">
            <Input
              type="time"
              step="300"
              value={st.entryTimeBroker}
              onChange={(e) => {
                if (e.target.value) setSt({ entryTimeBroker: e.target.value })
              }}
              className="h-8 w-28 bg-background font-mono text-[13px]"
              aria-label="Entry time"
            />
          </div>
        </div>

        {/* Close time — broker server clock, hard exit */}
        <div className="flex items-center gap-3 sm:grid sm:grid-cols-[minmax(0,1fr)_120px] sm:gap-4">
          <div className="min-w-0">
            <Label className="text-[13px]">
              Close time
              {st.exitTimeBroker !== DEFAULT_RISK_CONFIG.sessionTransition.exitTimeBroker ? (
                <span
                  aria-label="differs from default"
                  className="ml-1 inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full bg-foreground/50"
                />
              ) : null}
            </Label>
            <p className="mt-1 text-xs text-muted-foreground">
              Hard time exit, broker clock. Whichever of target, stop or this time
              comes first — the trade is closed here either way.
            </p>
          </div>
          <div className="shrink-0">
            <Input
              type="time"
              step="300"
              value={st.exitTimeBroker}
              onChange={(e) => {
                if (e.target.value) setSt({ exitTimeBroker: e.target.value })
              }}
              className="h-8 w-28 bg-background font-mono text-[13px]"
              aria-label="Close time"
            />
          </div>
        </div>

        <StNumberRow
          label="Min body (× ATR)"
          caption="Skip the day when the 10-minute body is smaller than this × ATR(14, M15). Ignored while the entry judge is live — NO_TRADE is the filter."
          suffix="×"
          max={3}
          value={st.minBodyAtr}
          onChange={(v) => {
            if (v !== null) setSt({ minBodyAtr: v })
          }}
          differs={st.minBodyAtr !== DEFAULT_RISK_CONFIG.sessionTransition.minBodyAtr}
        />

        <StNumberRow
          label="Stop (× ATR)"
          caption="Initial stop distance as a multiple of ATR(14, M15). Used only when the stop in pips is blank."
          suffix="×"
          max={5}
          minExclusive={0.1}
          value={st.slAtrMultiple}
          onChange={(v) => {
            if (v !== null) setSt({ slAtrMultiple: v })
          }}
          differs={st.slAtrMultiple !== DEFAULT_RISK_CONFIG.sessionTransition.slAtrMultiple}
        />

        <StNumberRow
          label="Take profit (R)"
          caption="Used only when the take profit in pips is blank."
          suffix="R"
          max={10}
          nullable
          value={st.takeProfitR ?? null}
          onChange={(v) => setSt({ takeProfitR: v })}
          differs={st.takeProfitR !== DEFAULT_RISK_CONFIG.sessionTransition.takeProfitR}
        />

        <StNumberRow
          label="Stop (pips)"
          caption="Fixed stop distance in pips (1 pip = $0.01). Set = replaces the ATR multiple. Live plan: 300."
          suffix="pips"
          max={100000}
          nullable
          value={st.slPips ?? null}
          onChange={(v) => setSt({ slPips: v === null ? null : Math.max(1, Math.round(v)) })}
          differs={st.slPips !== DEFAULT_RISK_CONFIG.sessionTransition.slPips}
        />

        <StNumberRow
          label="Take profit (pips)"
          caption="Fixed target in pips. Takes precedence over the R target. Live plan: 872 — the 08:30→09:15 average move."
          suffix="pips"
          max={100000}
          nullable
          value={st.takeProfitPips ?? null}
          onChange={(v) => setSt({ takeProfitPips: v === null ? null : Math.max(1, Math.round(v)) })}
          differs={st.takeProfitPips !== DEFAULT_RISK_CONFIG.sessionTransition.takeProfitPips}
        />

        {/* Entry judge — decides the side; replaces both the body rule and the filter. */}
        <div className="flex items-center justify-between gap-3 sm:grid sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-4">
          <div className="min-w-0">
            <Label className="text-[13px]">
              Entry judge
              {st.entryJudgeMode !== DEFAULT_RISK_CONFIG.sessionTransition.entryJudgeMode ? (
                <span
                  aria-label="differs from default"
                  className="ml-1 inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full bg-foreground/50"
                />
              ) : null}
            </Label>
            <p className="mt-1 text-xs text-muted-foreground">
              Live: Jev decides the side and NO_TRADE skips the day (no body
              filter). Off: the 10-minute body decides.
            </p>
          </div>
          <Select
            value={st.entryJudgeMode ?? 'off'}
            onValueChange={(v) => setSt({ entryJudgeMode: v as 'off' | 'live' })}
          >
            <SelectTrigger size="sm" aria-label="Entry judge" className="w-40">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="off">Off</SelectItem>
              <SelectItem value="live">Live (Jev)</SelectItem>
            </SelectContent>
          </Select>
        </div>

        {/* Telegram skip notices — boolean switch */}
        <div className="flex items-center justify-between gap-3 sm:grid sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-4">
          <div className="min-w-0">
            <Label className="text-[13px]">
              Telegram skip notices
              {st.notifySkips !== DEFAULT_RISK_CONFIG.sessionTransition.notifySkips ? (
                <span
                  aria-label="differs from default"
                  className="ml-1 inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full bg-foreground/50"
                />
              ) : null}
            </Label>
            <p className="mt-1 truncate text-xs text-muted-foreground">
              Notify on skipped days (no data, flat body, gate veto)
            </p>
          </div>
          <Switch
            checked={st.notifySkips}
            onCheckedChange={(v) => setSt({ notifySkips: v })}
            aria-label="Telegram skip notices"
          />
        </div>

        <p className="text-xs text-muted-foreground">
          Whatever the take profit does, an open position is closed at the close time.
        </p>
        <p className="font-mono text-xs text-muted-foreground">
          {st.entryTimeBroker} → {signalTime(st.entryTimeBroker)} signal · exit{' '}
          {st.exitTimeBroker} · TP{' '}
          {st.takeProfitPips != null
            ? `${st.takeProfitPips} pips`
            : st.takeProfitR != null
              ? `${st.takeProfitR}R`
              : '—'}{' '}
          · SL {st.slPips != null ? `${st.slPips} pips` : `${st.slAtrMultiple}×ATR`} ·{' '}
          {st.entryJudgeMode === 'live' ? 'judge live' : 'body rule'} · 1 trade/day
        </p>
        {stError !== null ? (
          <p role="alert" className="text-xs text-destructive">
            {stError}
          </p>
        ) : null}
      </section>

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
            disabled={!dirty || saving || stError !== null}
          >
            Save changes
          </Button>
        </div>
      </div>
    </div>
  )
}
