/**
 * RiskInputs — mono data block showing the internally-consistent risk
 * calculation for a trade: equity at entry, ATR, SL distance, computed lots
 * (raw / Kelly-adjusted / executed), risk USD + %.
 */
import { Info } from 'lucide-react'
import type { Trade } from '@/api/contract'
import { fmtPrice, fmtUsd, fmtUsdPlain } from './format'
import { computeTradeRisk } from './format'

interface RiskInputsProps {
  trade: Trade
  equityAtEntry: number
}

function Row({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-1">
      <span className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
        {label}
        {hint ? (
          <span className="font-mono text-[10px] text-muted-foreground/60">({hint})</span>
        ) : null}
      </span>
      <span className="font-numeric font-mono text-xs text-foreground">{value}</span>
    </div>
  )
}

export function RiskInputs({ trade, equityAtEntry }: RiskInputsProps) {
  const r = computeTradeRisk(trade, equityAtEntry)
  return (
    <div className="rounded-lg border bg-muted/30 p-3">
      <Row label="Equity at entry" value={fmtUsdPlain(r.equityAtEntry)} />
      <Row label="ATR (14)" value={fmtPrice(r.atr)} />
      <Row label="SL distance" value={`${fmtPrice(r.slDistance)} USD`} hint="|entry − SL|" />
      <Row label="TP distance" value={`${fmtPrice(r.tpDistance)} USD`} hint="1:${r.rr.toFixed(1)} R" />
      <Row label="Risk budget (1%)" value={fmtUsdPlain(r.riskBudgetUsd)} />
      <Row label="Lots (raw 1%)" value={r.rawLots.toFixed(2)} />
      <Row label="Lots (Kelly ¼ cap)" value={r.kellyLots.toFixed(2)} />
      <Row label="Lots (executed)" value={r.executedLots.toFixed(2)} />
      <Row label="Risk USD" value={fmtUsdPlain(r.riskUsd)} hint="lots × 100 × SL dist" />
      <Row label="Risk %" value={`${r.riskPct.toFixed(2)}%`} hint="risk ÷ equity" />
      <p className="mt-2 flex items-start gap-1.5 border-t pt-2 text-[11px] leading-relaxed text-muted-foreground">
        <Info strokeWidth={1.5} className="mt-0.5 size-3 shrink-0" />
        Sizing: raw 1% lots capped at quarter-Kelly on live stats (62% win rate, 1.4 payoff) —
        executed size was {r.executedLots.toFixed(2)} lots ({fmtUsd(r.riskUsd)} risk,{' '}
        {r.riskPct.toFixed(2)}% of equity).
      </p>
    </div>
  )
}