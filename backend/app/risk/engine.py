"""RiskEngine: position sizing + six gates in fixed order (plan §5.1, §5.3).

Sizing order (§5.1): budget = equity × min(riskPerTradePct, kelly pct) →
lots = budget ÷ (SLdist × contractSize) → maxPositionPct ceiling → round
DOWN to volume step, floor at volume-min → re-check openRiskCapPct incl.
candidate; veto (never round up into violation).

Gates (fixed order, structured :class:`Violation` each): 1 paused → 2
daily-loss 4% (UTC day, halt) → 3 drawdown 5% (cooldown) → 4 open-risk 3%
(per-ticket, never netted) → 5 session filter → 6 max-notional. The engine
READS paused state; it does not own it.

New ``RiskConfig`` fields (Wave 4) are read defensively with ``getattr``
defaults so old stored configs still load.

Pure module: stdlib + :mod:`app.broker.base` value types + risk siblings.
No MT5/Mongo/FastAPI/Backtrader imports.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from app.broker.base import PositionData, SymbolSpec
from app.risk.session import BlockedWindow, entry_allowed
from app.risk.types import SizingResult, Violation


@dataclass(frozen=True, slots=True)
class TradeIdea:
    """One trade candidate: stop distance (price units) and entry price."""

    sl_distance: float
    price: float
    direction: Literal["long", "short"] = "long"


def _cfg(config: Any, name: str, default: Any) -> Any:
    if isinstance(config, Mapping):
        return config.get(name, default)
    return getattr(config, name, default)


def sl_distance_from_atr(atr_value: float, config: Any) -> float:
    """SL distance = ATR × ``atrSlMultiplier`` (default 1.5, plan §5.1)."""
    return float(atr_value * _cfg(config, "atrSlMultiplier", 1.5))


def tp_distance(sl_distance: float, config: Any) -> float:
    """TP distance = SL × ``riskReward`` (default 2.0, plan §5.1)."""
    return float(sl_distance * _cfg(config, "riskReward", 2.0))


def drawdown_cooldown_until(now: datetime, config: Any) -> datetime:
    """Return ``now + coolingOffHours`` for a fresh drawdown trip (plan §5.3)."""
    return now + timedelta(hours=float(_cfg(config, "coolingOffHours", 24)))


def open_risk_usd(
    positions: Sequence[PositionData],
    specs: Mapping[str, SymbolSpec],
) -> float:
    """Aggregate stop-distance risk in USD, per ticket, never netted.

    Mirrors :meth:`AccountService.summarize`: SL-less positions contribute 0,
    as do positions with no known spec. Hedging long+short tickets sum.
    """
    total = 0.0
    for p in positions:
        if p.sl == 0:
            continue
        spec = specs.get(p.symbol)
        if spec is None:
            continue
        total += abs(p.price_open - p.sl) * spec.contract_size * p.volume
    return total


def evaluate(
    idea: TradeIdea,
    *,
    equity: float,
    config: Any,
    spec: SymbolSpec,
    now: datetime,
    day_baseline: float | None = None,
    peak_equity: float | None = None,
    positions: Sequence[PositionData] = (),
    specs: Mapping[str, SymbolSpec] | None = None,
    paused: bool = False,
    blocked_windows: tuple[BlockedWindow, ...] | list[BlockedWindow] = (),
    kelly_pct: float | None = None,
    drawdown_cooldown_until: datetime | None = None,
) -> SizingResult:
    """Size one trade idea and run the six gates; first trip wins."""
    risk_cap = _cfg(config, "riskPerTradePct", 1.0)
    daily_cap = _cfg(config, "dailyLossCapPct", 4.0)
    dd_gate = _cfg(config, "drawdownGatePct", 5.0)
    open_cap = _cfg(config, "openRiskCapPct", 3.0)
    max_pos_pct = _cfg(config, "maxPositionPct", 10.0)

    # Gate 1 — paused.
    if paused:
        return SizingResult(
            lots=0.0,
            risk_usd=0.0,
            sl_distance=idea.sl_distance,
            veto=Violation(gate="paused", observed="paused", threshold="running", action="veto"),
        )
    # Gate 2 — daily loss (strictly greater trips; exactly 4% holds).
    if day_baseline is not None and day_baseline > 0 and equity >= 0:
        loss_pct = (day_baseline - equity) / day_baseline * 100.0
        if loss_pct > daily_cap:
            return SizingResult(
                lots=0.0,
                risk_usd=0.0,
                sl_distance=idea.sl_distance,
                veto=Violation(
                    gate="daily_loss", observed=loss_pct, threshold=daily_cap, action="halt"
                ),
            )
    # Gate 3 — drawdown (greater-or-equal trips; exactly 5% trips) + cooldown.
    if peak_equity is not None and peak_equity > 0 and equity >= 0:
        dd_pct = max(0.0, (peak_equity - equity) / peak_equity * 100.0)
        if dd_pct >= dd_gate:
            return SizingResult(
                lots=0.0,
                risk_usd=0.0,
                sl_distance=idea.sl_distance,
                veto=Violation(
                    gate="drawdown",
                    observed=dd_pct,
                    threshold=dd_gate,
                    action="cooldown",
                    manual_review=True,
                ),
            )
    if drawdown_cooldown_until is not None and now < drawdown_cooldown_until:
        remaining = (drawdown_cooldown_until - now).total_seconds() / 3600.0
        return SizingResult(
            lots=0.0,
            risk_usd=0.0,
            sl_distance=idea.sl_distance,
            veto=Violation(
                gate="drawdown",
                observed=f"cooldown {remaining:.1f}h left",
                threshold=f"{_cfg(config, 'coolingOffHours', 24)}h",
                action="cooldown",
                manual_review=True,
            ),
        )

    # Sizing (§5.1).
    if equity <= 0 or idea.sl_distance <= 0 or spec.contract_size <= 0:
        return SizingResult(
            lots=0.0,
            risk_usd=0.0,
            sl_distance=idea.sl_distance,
            veto=Violation(
                gate="sizing",
                observed=equity,
                threshold="positive equity and SL distance",
                action="veto",
            ),
        )
    effective_pct = risk_cap if kelly_pct is None else min(risk_cap, kelly_pct)
    budget = equity * effective_pct / 100.0
    raw_lots = budget / (idea.sl_distance * spec.contract_size)
    if idea.price > 0 and spec.contract_size > 0:
        max_lots = equity * max_pos_pct / 100.0 / (idea.price * spec.contract_size)
        raw_lots = min(raw_lots, max_lots)
    lots = (
        math.floor(raw_lots / spec.volume_step) * spec.volume_step
        if (spec.volume_step > 0)
        else raw_lots
    )
    lots = round(lots, 8)
    if lots < spec.volume_min:
        lots = spec.volume_min  # floor at min; gates below still apply
    if lots <= 0:
        return SizingResult(
            lots=0.0,
            risk_usd=0.0,
            sl_distance=idea.sl_distance,
            veto=Violation(gate="max_notional", observed=0.0, threshold=max_pos_pct, action="veto"),
        )
    risk_usd = lots * idea.sl_distance * spec.contract_size

    # Gate 4 — open-risk cap incl. candidate.
    spec_map = dict(specs) if specs is not None else {spec.symbol: spec}
    total_risk = open_risk_usd(positions, spec_map) + risk_usd
    if total_risk / equity * 100.0 > open_cap:
        return SizingResult(
            lots=0.0,
            risk_usd=0.0,
            sl_distance=idea.sl_distance,
            veto=Violation(
                gate="open_risk",
                observed=total_risk / equity * 100.0,
                threshold=open_cap,
                action="veto",
            ),
        )
    # Gate 5 — session filter (Friday cutoff + Sunday reopen from config).
    friday_cutoff = str(_cfg(config, "fridayEntryCutoffGMT", "21:30")).split()[0]
    sunday_reopen = str(_cfg(config, "sundayReopenGMT", "22:05")).split()[0]
    allowed, reason = entry_allowed(
        now,
        blocked_windows,
        friday_cutoff=friday_cutoff,
        sunday_reopen=sunday_reopen,
    )
    if not allowed:
        return SizingResult(
            lots=0.0,
            risk_usd=0.0,
            sl_distance=idea.sl_distance,
            veto=Violation(
                gate="session",
                observed=reason or "blocked",
                threshold="open session",
                action="block",
            ),
        )
    # Gate 6 — max notional (even floored min breaching vetoes).
    if idea.price > 0:
        notional_pct = lots * idea.price * spec.contract_size / equity * 100.0
        if notional_pct > max_pos_pct:
            return SizingResult(
                lots=0.0,
                risk_usd=0.0,
                sl_distance=idea.sl_distance,
                veto=Violation(
                    gate="max_notional", observed=notional_pct, threshold=max_pos_pct, action="veto"
                ),
            )
    return SizingResult(lots=lots, risk_usd=risk_usd, sl_distance=idea.sl_distance, veto=None)


__all__ = [
    "TradeIdea",
    "drawdown_cooldown_until",
    "evaluate",
    "open_risk_usd",
    "sl_distance_from_atr",
    "tp_distance",
]
