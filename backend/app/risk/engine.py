"""RiskEngine: position sizing + six gates in fixed order (plan §5.1, §5.3).

Sizing order (§5.1): budget = equity × min(riskPerTradePct, kelly pct) →
lots = budget ÷ (SLdist × contractSize) → maxPositionPct ceiling → round
DOWN to volume step, floor at volume-min → re-check openRiskCapPct incl.
candidate; veto (never round up into violation).

Gates (fixed order, structured :class:`Violation` each): 1 paused → 2
daily-loss 4% (UTC day, halt) → 3 drawdown 5% (cooldown) → 4 open-risk 3%
(per-ticket, never netted) → 5 session filter → 6 max-notional. The engine
READS paused state; it does not own it.

Phase 5 (roadmap 5.2-5.4) adds three OPTIONAL post-gate checks that run only
when their ``RiskConfig`` knob is set, so the default path stays byte-identical:
``per_direction_risk`` (open risk in the candidate's direction + candidate),
``portfolio_heat`` (total open risk + candidate), and ``max_symbol_positions``
(concurrent tickets on the symbol). ``portfolio_heat`` is *additive* to gate 4:
it is only observable when it is stricter than ``openRiskCapPct`` (or that cap
is raised), since gate 4 is unchanged and trips first otherwise.

New ``RiskConfig`` fields (Wave 4 / Phase 5) are read defensively with
``getattr`` defaults so old stored configs still load.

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

#: Bounds for :func:`volatility_target_scale` (roadmap 5.2). The target/realized
#: ratio is clamped into ``[VOL_TARGET_MIN_SCALE, VOL_TARGET_MAX_SCALE]`` so a
#: single noisy vol estimate can never blow the budget up or crush it to zero.
VOL_TARGET_MIN_SCALE = 0.25
VOL_TARGET_MAX_SCALE = 2.0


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
    """Return ``now + coolingOffHours`` (the fresh-trip arming time, plan §5.3)."""
    return now + timedelta(hours=float(_cfg(config, "coolingOffHours", 24)))


def resolve_drawdown_state(
    now: datetime,
    equity: float,
    peak_equity: float,
    cooldown_until: datetime | None,
) -> tuple[float, datetime | None]:
    """Expire a drawdown cooldown, resetting the baseline when it has passed.

    Pure, no IO. Called at the start of every bar/observation BEFORE folding the
    running peak: once ``cooldown_until`` is in the past the frozen baseline is
    useless (equity cannot recover from a peak that is never revisited), so it is
    reset to the current ``equity`` and the cooldown cleared — trading resumes and
    a *fresh* 5% fall from the new level is then required. While the cooldown is
    unset or still active the inputs pass through unchanged.
    """
    if cooldown_until is not None and now >= cooldown_until:
        return equity, None
    return peak_equity, cooldown_until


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


def open_risk_usd_by_side(
    positions: Sequence[PositionData],
    specs: Mapping[str, SymbolSpec],
) -> dict[str, float]:
    """Per-direction stop-distance risk in USD, per ticket, never netted.

    Same per-position arithmetic as :func:`open_risk_usd` (SL-less and
    spec-less positions contribute 0), but bucketed by ``PositionData.side`` so
    hedging tickets are reported separately rather than summed into one number.
    """
    by_side: dict[str, float] = {}
    for p in positions:
        if p.sl == 0:
            continue
        spec = specs.get(p.symbol)
        if spec is None:
            continue
        risk = abs(p.price_open - p.sl) * spec.contract_size * p.volume
        by_side[p.side] = by_side.get(p.side, 0.0) + risk
    return by_side


def positions_by_symbol(positions: Sequence[PositionData]) -> dict[str, int]:
    """Count open tickets per symbol (hedging accounts keep both sides)."""
    counts: dict[str, int] = {}
    for p in positions:
        counts[p.symbol] = counts.get(p.symbol, 0) + 1
    return counts


def volatility_target_scale(
    realized_daily_vol_pct: float,
    target_daily_vol_pct: float,
    *,
    min_scale: float = VOL_TARGET_MIN_SCALE,
    max_scale: float = VOL_TARGET_MAX_SCALE,
) -> float:
    """Scale factor making expected daily portfolio vol ≈ the target (5.2).

    ``target / realized``, clamped into ``[min_scale, max_scale]``. A
    non-positive realized vol or target is not a usable estimate, so it returns
    ``1.0`` (no change) rather than dividing by zero. This is a single-symbol
    system, so "portfolio vol" == the one symbol's realized daily vol; the
    factor multiplies the risk budget (smaller vol ⇒ larger size, and vice
    versa). Pure and total.
    """
    if (
        not math.isfinite(realized_daily_vol_pct)
        or not math.isfinite(target_daily_vol_pct)
        or realized_daily_vol_pct <= 0.0
        or target_daily_vol_pct <= 0.0
    ):
        return 1.0
    scale = target_daily_vol_pct / realized_daily_vol_pct
    return float(min(max(scale, min_scale), max_scale))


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
    p_win: float | None = None,
    realized_daily_vol_pct: float | None = None,
    primary_multiplier: float | None = None,
) -> SizingResult:
    """Size one trade idea and run the six gates; first trip wins.

    ``p_win`` (Phase 4 meta-filter, roadmap 4.5) is an optional ``P(win)`` from
    :mod:`app.meta.service`. When the config's ``metaFilterMode`` is active and a
    probability is supplied, the sizing budget is scaled by
    :func:`app.meta.model.size_from_pwin`; a zero multiplier vetoes at the
    ``meta`` gate. With ``metaFilterMode`` ``"off"`` (the default) or ``p_win``
    ``None`` the output is **byte-identical** to the pre-Phase-4 engine — the
    filter is inert until a model artifact exists and a caller supplies a
    probability. The filter can only shrink size or veto; it never sets
    direction, entry, or exit.

    Phase 5 additions are all inert by default:

    * ``realized_daily_vol_pct`` + config ``volatilityTargetDailyPct`` (roadmap
      5.2): when both are set the risk budget is multiplied by
      :func:`volatility_target_scale`, targeting ``volatilityTargetDailyPct``.
    * config ``kellyFromPwin`` (roadmap 5.3): when set and ``p_win`` is given
      with no explicit ``kelly_pct``, derive the Kelly cap from the filter's
      probability via :func:`app.risk.kelly.kelly_fraction_from_pwin`.
    * config ``perDirectionOpenRiskCapPct`` / ``portfolioHeatPct`` /
      ``maxPositionsPerSymbol`` (roadmap 5.4): post-gate vetoes, each consulted
      only when non-``None``.

    With every Phase 5 knob ``None``/``False`` (and ``realized_daily_vol_pct``
    ``None``) the output is byte-identical to the pre-Phase-5 engine.

    ``primary_multiplier`` (Phase 7 bandit, roadmap Phase 7) is an optional
    per-primary size multiplier from :mod:`app.bandit.service`. When the config's
    ``primaryWeightMode`` is active and a multiplier is supplied the lots are
    scaled by it; it may boost as well as shrink (the caller clamps to its own
    band, default ``[0.5, 1.5]``). It runs AFTER the shrink-only Phase-4 meta
    block, so the two compound (e.g. meta 0.5x then primary 1.5x nets 0.75x) and
    gates 4/6 re-check the resized risk/notional, so a boost can never bypass a
    cap. With the knob off or no multiplier the output is byte-identical to the
    pre-Phase-7 engine.
    """
    risk_cap = _cfg(config, "riskPerTradePct", 1.0)
    daily_cap = _cfg(config, "dailyLossCapPct", 4.0)
    dd_gate = _cfg(config, "drawdownGatePct", 5.0)
    open_cap = _cfg(config, "openRiskCapPct", 3.0)
    # Fallback matches ``DEFAULT_RISK_CONFIG.maxPositionPct`` (150, roadmap 5.1):
    # a bare/partial config must not silently re-apply the old 10% notional cap.
    max_pos_pct = _cfg(config, "maxPositionPct", 150.0)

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
    # ACTIVE cooldown is checked FIRST so an already-cooling verdict is reported
    # as a cooldown (string observed, never re-armed by callers keying on the
    # numeric dd_pct); the numeric ``observed=<dd_pct>`` is a FRESH trip only.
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
    # Phase 5.3: derive the Kelly cap from the filter's P(win) when asked and no
    # explicit ``kelly_pct`` was passed. Off by default; the existing
    # ``kelly_pct`` path is untouched (an explicit value always wins).
    vol_target = _cfg(config, "volatilityTargetDailyPct", None)
    vol_scale = 1.0
    if vol_target is not None and realized_daily_vol_pct is not None:
        vol_scale = volatility_target_scale(
            realized_daily_vol_pct,
            float(vol_target),
            min_scale=float(_cfg(config, "volTargetMinScale", VOL_TARGET_MIN_SCALE)),
            max_scale=float(_cfg(config, "volTargetMaxScale", VOL_TARGET_MAX_SCALE)),
        )
    if kelly_pct is None and p_win is not None and bool(_cfg(config, "kellyFromPwin", False)):
        from app.risk.kelly import kelly_fraction_from_pwin

        kelly_pct = kelly_fraction_from_pwin(
            p_win,
            payoff=float(_cfg(config, "riskReward", 2.0)),
            kelly_fraction=float(_cfg(config, "kellyFraction", 0.25)),
        )
    effective_pct = risk_cap if kelly_pct is None else min(risk_cap, kelly_pct)
    budget = equity * effective_pct / 100.0 * vol_scale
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
    # Phase 4 meta-filter sizing (roadmap 4.5): scale by P(win) when the caller
    # supplied one. Off by default; the import is lazy so the hot path never
    # pays for it, and with the knob off ``meta_mult`` stays 1.0.
    meta_mode = _cfg(config, "metaFilterMode", "off")
    if meta_mode != "off" and p_win is not None:
        from app.meta.model import size_from_pwin

        meta_mult = size_from_pwin(p_win, meta_mode)
        if meta_mult <= 0.0:
            return SizingResult(
                lots=0.0,
                risk_usd=0.0,
                sl_distance=idea.sl_distance,
                veto=Violation(gate="meta", observed=p_win, threshold=meta_mode, action="veto"),
            )
        if meta_mult < 1.0:
            lots = round(lots * meta_mult, 8)
            if spec.volume_step > 0:
                lots = math.floor(lots / spec.volume_step) * spec.volume_step
                lots = round(lots, 8)
            if lots <= 0.0:
                return SizingResult(
                    lots=0.0,
                    risk_usd=0.0,
                    sl_distance=idea.sl_distance,
                    veto=Violation(gate="meta", observed=p_win, threshold=meta_mode, action="veto"),
                )
    # Phase 7 primary-weight sizing (roadmap Phase 7): scale by a per-primary
    # multiplier the caller derived from app.bandit.service. Off by default; with
    # ``primaryWeightMode`` off or no multiplier supplied the output is
    # byte-identical to the pre-Phase-7 engine. Unlike the meta filter this may
    # BOOST as well as shrink (the caller already clamps to its own band, e.g.
    # [0.5, 1.5]); gates 4/6 below still re-check the resized risk/notional, so a
    # boost can never bypass a cap. It only reallocates weight among primaries --
    # it never sets direction, entry, or exit.
    primary_mode = _cfg(config, "primaryWeightMode", "off")
    if primary_mode != "off" and primary_multiplier is not None:
        if not math.isfinite(primary_multiplier) or primary_multiplier <= 0.0:
            return SizingResult(
                lots=0.0,
                risk_usd=0.0,
                sl_distance=idea.sl_distance,
                veto=Violation(
                    gate="primary",
                    observed=primary_multiplier,
                    threshold=primary_mode,
                    action="veto",
                ),
            )
        if primary_multiplier != 1.0:
            lots = round(lots * primary_multiplier, 8)
            if spec.volume_step > 0:
                lots = math.floor(lots / spec.volume_step) * spec.volume_step
                lots = round(lots, 8)
            if lots <= 0.0:
                return SizingResult(
                    lots=0.0,
                    risk_usd=0.0,
                    sl_distance=idea.sl_distance,
                    veto=Violation(
                        gate="primary",
                        observed=primary_multiplier,
                        threshold=primary_mode,
                        action="veto",
                    ),
                )
    risk_usd = lots * idea.sl_distance * spec.contract_size

    # Gate 4 — open-risk cap incl. candidate. When ``portfolioHeatPct`` is set
    # it IS the heat budget (roadmap 5.4), so it replaces the legacy
    # ``openRiskCapPct`` here rather than being a second, unreachable check
    # (they measure the same quantity). Otherwise the legacy cap applies.
    spec_map = dict(specs) if specs is not None else {spec.symbol: spec}
    heat_cap = _cfg(config, "portfolioHeatPct", None)
    open_gate = "portfolio_heat" if heat_cap is not None else "open_risk"
    open_threshold = float(heat_cap) if heat_cap is not None else open_cap
    total_risk = open_risk_usd(positions, spec_map) + risk_usd
    if total_risk / equity * 100.0 > open_threshold:
        return SizingResult(
            lots=0.0,
            risk_usd=0.0,
            sl_distance=idea.sl_distance,
            veto=Violation(
                gate=open_gate,
                observed=total_risk / equity * 100.0,
                threshold=open_threshold,
                action="veto",
            ),
        )
    # Gate 5 — session filter (Friday cutoff + Sunday reopen from config).
    friday_cutoff = str(_cfg(config, "fridayEntryCutoffGMT", "20:00")).split()[0]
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
    # Phase 5.4 post-gate checks — additive, each consulted only when set, so the
    # default (all ``None``) path is byte-identical. ``portfolio_heat`` is NOT
    # here: it replaces gate 4's threshold above (same quantity). Order here:
    # per-direction, then per-symbol count.
    per_dir_cap = _cfg(config, "perDirectionOpenRiskCapPct", None)
    if per_dir_cap is not None:
        side_risk = open_risk_usd_by_side(positions, spec_map)
        dir_pct = (side_risk.get(idea.direction, 0.0) + risk_usd) / equity * 100.0
        if dir_pct > per_dir_cap:
            return SizingResult(
                lots=0.0,
                risk_usd=0.0,
                sl_distance=idea.sl_distance,
                veto=Violation(
                    gate="per_direction_risk",
                    observed=dir_pct,
                    threshold=per_dir_cap,
                    action="veto",
                ),
            )
    max_per_symbol = _cfg(config, "maxPositionsPerSymbol", None)
    if max_per_symbol is not None:
        counts = positions_by_symbol(positions)
        if counts.get(spec.symbol, 0) >= max_per_symbol:
            return SizingResult(
                lots=0.0,
                risk_usd=0.0,
                sl_distance=idea.sl_distance,
                veto=Violation(
                    gate="max_symbol_positions",
                    observed=float(counts.get(spec.symbol, 0)),
                    threshold=float(max_per_symbol),
                    action="veto",
                ),
            )
    return SizingResult(lots=lots, risk_usd=risk_usd, sl_distance=idea.sl_distance, veto=None)


__all__ = [
    "VOL_TARGET_MAX_SCALE",
    "VOL_TARGET_MIN_SCALE",
    "TradeIdea",
    "drawdown_cooldown_until",
    "evaluate",
    "open_risk_usd",
    "open_risk_usd_by_side",
    "positions_by_symbol",
    "resolve_drawdown_state",
    "sl_distance_from_atr",
    "tp_distance",
    "volatility_target_scale",
]
