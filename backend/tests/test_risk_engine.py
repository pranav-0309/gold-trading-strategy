"""RiskEngine sizing + six-gates tests (plan §5.1, §5.3, §12 rows)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.broker.base import PositionData, SymbolSpec
from app.db.models import DEFAULT_RISK_CONFIG, RiskConfig
from app.risk.engine import (
    VOL_TARGET_MAX_SCALE,
    VOL_TARGET_MIN_SCALE,
    TradeIdea,
    drawdown_cooldown_until,
    evaluate,
    open_risk_usd,
    open_risk_usd_by_side,
    positions_by_symbol,
    resolve_drawdown_state,
    sl_distance_from_atr,
    tp_distance,
    volatility_target_scale,
)
from app.risk.kelly import kelly_fraction_from_pwin

WED_15H = datetime(2026, 9, 16, 15, 0, tzinfo=UTC)  # open session


def _spec(
    contract_size: float = 100.0,
    vmin: float = 0.01,
    step: float = 0.01,
) -> SymbolSpec:
    return SymbolSpec(
        symbol="XAUUSD-VIP",
        digits=2,
        point=0.01,
        contract_size=contract_size,
        tick_value=1.0,
        volume_min=vmin,
        volume_step=step,
        visible=True,
    )


def _pos(
    ticket: int = 1,
    entry: float = 2650.0,
    sl: float = 2647.0,
    lots: float = 0.10,
    side: str = "long",  # type: ignore[arg-type]
) -> PositionData:
    return PositionData(
        ticket=ticket,
        symbol="XAUUSD-VIP",
        side=side,
        volume=lots,
        price_open=entry,
        sl=sl,
        tp=2656.0,
        time_ms=1_700_000_000_000,
        profit=0.0,
        swap=0.0,
    )


def _cfg(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "riskPerTradePct": 1.0,
        "dailyLossCapPct": 4.0,
        "drawdownGatePct": 5.0,
        "openRiskCapPct": 3.0,
        "maxPositionPct": 1000.0,
        "kellyFraction": 0.25,
        "atrPeriod": 14,
        "coolingOffHours": 24,
        "trailingStopEnabled": False,
    }
    base.update(over)
    return base


# --- sizing (§5.1) ---


def test_sizing_lots_math() -> None:
    # budget = 100_000 * 1% = 1000; lots = 1000 / (3.0 * 100) = 3.333… → 3.33
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
    )
    assert res.veto is None
    assert res.lots == 3.33
    assert res.sl_distance == 3.0
    assert res.risk_usd == pytest.approx(3.33 * 3.0 * 100.0)


def test_kelly_only_shrinks_never_grows() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
        kelly_pct=0.2,  # effective = min(1.0, 0.2)
    )
    assert res.veto is None
    assert res.lots == pytest.approx(200.0 / 300.0, abs=0.011)


def test_kelly_above_cap_uses_cap() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
        kelly_pct=5.0,
    )
    assert res.veto is None
    assert res.lots == 3.33


def test_volume_step_rounds_down() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(step=0.5),
        now=WED_15H,
    )
    assert res.veto is None
    assert res.lots == 3.0


def test_volume_min_floor_then_veto_if_breach() -> None:
    # Tiny equity → raw lots below min; floored to min breaches maxPositionPct → veto.
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100.0,
        config=_cfg(maxPositionPct=0.01),
        spec=_spec(),
        now=WED_15H,
    )
    assert res.veto is not None
    assert res.lots == 0.0


def test_zero_equity_veto() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=0.0,
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
    )
    assert res.veto is not None
    assert res.lots == 0.0


def test_sl_less_idea_vetoed() -> None:
    res = evaluate(
        TradeIdea(sl_distance=0.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
    )
    assert res.veto is not None


def test_option_a_sizing_releases_the_old_notional_ceiling() -> None:
    """P0-3: 10% notional capped gold at ~0.02 lots; 150% + 0.5% risk sizes it."""
    idea = TradeIdea(sl_distance=8.46, price=4160.0)
    old = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(maxPositionPct=10.0, riskPerTradePct=1.0),
        spec=_spec(),
        now=WED_15H,
    )
    assert old.veto is None
    assert old.lots == 0.02

    for risk_pct in (0.5, 1.0):
        new = evaluate(
            idea,
            equity=100_000.0,
            config=_cfg(maxPositionPct=150.0, riskPerTradePct=risk_pct),
            spec=_spec(),
            now=WED_15H,
        )
        assert new.veto is None
        assert new.lots == 0.36
        assert new.risk_usd == pytest.approx(0.36 * 8.46 * 100.0)
        assert new.risk_usd < 100_000.0 * risk_pct / 100.0


def test_max_position_ceiling_caps_lots() -> None:
    # maxPositionPct=3 → notional ≤ 3000 → lots ≤ 3000/265000 ≈ 0.0113 → 0.01
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(maxPositionPct=3.0),
        spec=_spec(),
        now=WED_15H,
    )
    assert res.veto is None
    assert res.lots == 0.01


# --- gates (§5.3, fixed order) ---


def test_gate1_paused_vetoes_first() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
        paused=True,
        day_baseline=200_000.0,  # daily-loss would also trip; paused must win
    )
    assert res.veto is not None
    assert res.veto.gate == "paused"


def test_gate2_daily_loss_boundary() -> None:
    # Exactly 4% loss holds.
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=96_000.0,
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
        day_baseline=100_000.0,
    )
    assert res.veto is None
    # 4.01% trips.
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=95_990.0,
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
        day_baseline=100_000.0,
    )
    assert res.veto is not None
    assert res.veto.gate == "daily_loss"
    assert res.veto.action == "halt"


def test_gate3_drawdown_boundary() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=95_010.0,  # 4.99% DD
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
        peak_equity=100_000.0,
    )
    assert res.veto is None
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=95_000.0,  # exactly 5% trips
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
        peak_equity=100_000.0,
    )
    assert res.veto is not None
    assert res.veto.gate == "drawdown"
    assert res.veto.action == "cooldown"


def test_gate4_open_risk_cap_with_candidate() -> None:
    # Existing: 0.10 lots × 3.0 × 100 = 30 USD on 1000 equity = 3% already;
    # any candidate pushes over → veto.
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=1_000.0,
        config=_cfg(riskPerTradePct=0.1, maxPositionPct=1000.0),
        spec=_spec(),
        now=WED_15H,
        positions=[_pos()],
    )
    assert res.veto is not None
    assert res.veto.gate == "open_risk"


def test_gate4_hedging_never_netted() -> None:
    long = _pos(ticket=1, side="long")
    short = _pos(ticket=2, side="short")
    # Each ticket risks 30 USD; netted view would be 0, per-ticket is 60.
    assert open_risk_usd([long, short], {"XAUUSD-VIP": _spec()}) == 60.0


def test_gate4_sl_less_positions_contribute_zero() -> None:
    nosl = _pos(ticket=9, sl=0.0)
    assert open_risk_usd([nosl], {"XAUUSD-VIP": _spec()}) == 0.0


def test_gate5_session_filter_blocks_rollover() -> None:
    ts = datetime(2026, 9, 16, 21, 30, tzinfo=UTC)
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=ts,
    )
    assert res.veto is not None
    assert res.veto.gate == "session"


def test_gate6_max_notional_veto() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(maxPositionPct=0.001),  # even 0.01 lots breaches
        spec=_spec(),
        now=WED_15H,
    )
    assert res.veto is not None
    assert res.veto.gate == "max_notional"


def test_gate_order_daily_before_drawdown() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=90_000.0,
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
        day_baseline=100_000.0,  # 10% daily loss
        peak_equity=100_000.0,  # 10% drawdown too
    )
    assert res.veto is not None
    assert res.veto.gate == "daily_loss"


def test_violation_shape() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
        paused=True,
    )
    assert res.veto is not None
    assert res.veto.observed is not None
    assert res.veto.threshold is not None
    assert res.veto.action in ("veto", "halt", "cooldown", "block")


# --- SL/TP construction ---


def test_sl_tp_construction() -> None:
    assert sl_distance_from_atr(2.0, _cfg()) == 3.0
    assert tp_distance(3.0, _cfg()) == 6.0


def test_old_config_without_new_fields_still_loads() -> None:
    assert sl_distance_from_atr(2.0, {}) == 3.0
    assert tp_distance(3.0, {}) == 6.0
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config={},
        spec=_spec(),
        now=WED_15H,
    )
    # Empty config → all defaults; the engine fallback for maxPositionPct now
    # matches the model default (150, roadmap 5.1). At $2650 gold with a 3.0
    # stop, 1% risk wants 3.33 lots (~882% notional), so the 150% catastrophe
    # guard caps it to 0.56 lots — far above the old 10% cap's 0.03, and no veto.
    assert res.veto is None
    assert res.lots == 0.56


# --- drawdown cooldown: fresh-trip vs already-cooling, and the deadlock fix ---


def test_drawdown_deadlock_fix_fresh_trip_then_cooldown_then_reset() -> None:
    """Regression: a frozen peak must not re-trip the drawdown gate forever.

    Drives the pure engine + :func:`resolve_drawdown_state` the way the backtest
    loop does: equity sits 6% below a 100k peak (peak never revisited). Under the
    old order gate 3 returned a numeric (fresh-trip) veto every bar, so callers
    re-armed the cooldown on every bar and trading never resumed.
    """
    cfg = _cfg()
    peak = 100_000.0
    equity = 94_000.0  # 6% below peak, >= 5% gate
    t0 = WED_15H

    # (a) First call: no cooldown yet → FRESH trip (numeric observed).
    fresh = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=equity,
        config=cfg,
        spec=_spec(),
        now=t0,
        peak_equity=peak,
    )
    assert fresh.veto is not None and fresh.veto.gate == "drawdown"
    assert isinstance(fresh.veto.observed, (int, float))
    assert fresh.veto.manual_review is True

    # Arm the cooldown exactly as the loop does on a fresh trip.
    cooldown = drawdown_cooldown_until(t0, cfg)

    # (b) While cooling down: verdict is a cooldown (string), never re-armed.
    cooling = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=equity,
        config=cfg,
        spec=_spec(),
        now=t0 + timedelta(hours=1),
        peak_equity=peak,
        drawdown_cooldown_until=cooldown,
    )
    assert cooling.veto is not None and cooling.veto.gate == "drawdown"
    assert isinstance(cooling.veto.observed, str)
    assert cooling.veto.action == "cooldown" and cooling.veto.manual_review is True

    # (c) After expiry the helper resets the baseline to current equity, so the
    # same depressed equity is no longer a drawdown and (d) entries resume.
    after = t0 + timedelta(hours=25)
    new_peak, new_cooldown = resolve_drawdown_state(after, equity, peak, cooldown)
    assert new_peak == equity and new_cooldown is None
    resumed = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=equity,
        config=cfg,
        spec=_spec(),
        now=after,
        peak_equity=new_peak,
        drawdown_cooldown_until=new_cooldown,
    )
    assert resumed.veto is None
    assert resumed.lots > 0.0


# --- Phase 5.1: make risk bind (maxPositionPct is a catastrophe guard) ---


def test_default_max_position_pct_is_150_and_bounded_200() -> None:
    assert DEFAULT_RISK_CONFIG.maxPositionPct == 150
    base = DEFAULT_RISK_CONFIG.model_dump()
    assert RiskConfig(**{**base, "maxPositionPct": 200}).maxPositionPct == 200
    with pytest.raises(ValidationError):
        RiskConfig(**{**base, "maxPositionPct": 201})


def test_risk_pct_binds_at_150_not_a_10pct_notional_cap() -> None:
    # notional_pct == riskPct * price / sl_distance; sl=50 at riskPct=1 and
    # price=2650 gives 53% notional -- allowed under 150, capped hard at 10.
    # risk-based size: 100_000 * 1% / (50 * 100) = 0.2 lots, risk 1000 USD (1%).
    bound = evaluate(
        TradeIdea(sl_distance=50.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(maxPositionPct=150.0),
        spec=_spec(),
        now=WED_15H,
    )
    assert bound.veto is None
    assert bound.lots == pytest.approx(0.2)
    assert bound.risk_usd == pytest.approx(1000.0)
    # The old 10% ceiling capped the same idea to a fraction of the risk budget.
    capped = evaluate(
        TradeIdea(sl_distance=50.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(maxPositionPct=10.0),
        spec=_spec(),
        now=WED_15H,
    )
    assert capped.veto is None
    assert capped.lots < bound.lots


# --- Phase 5.2: volatility targeting ---


def test_volatility_target_scale_clamps() -> None:
    assert volatility_target_scale(2.0, 1.0) == pytest.approx(0.5)
    assert volatility_target_scale(1.0, 1.0) == pytest.approx(1.0)
    # Non-positive realized vol or target is not a usable estimate -> no change.
    assert volatility_target_scale(0.0, 1.0) == 1.0
    assert volatility_target_scale(-3.0, 1.0) == 1.0
    assert volatility_target_scale(1.0, 0.0) == 1.0
    # Non-finite inputs are not usable estimates -> inert (never NaN-propagate).
    assert volatility_target_scale(float("nan"), 1.0) == 1.0
    assert volatility_target_scale(float("inf"), 1.0) == 1.0
    assert volatility_target_scale(1.0, float("nan")) == 1.0
    # Extreme ratios clamp to the exposed bounds.
    assert volatility_target_scale(0.1, 1.0) == VOL_TARGET_MAX_SCALE  # 10x -> 2.0
    assert volatility_target_scale(100.0, 1.0) == VOL_TARGET_MIN_SCALE  # 0.01 -> 0.25
    # Bounds are overridable.
    assert volatility_target_scale(2.0, 1.0, min_scale=0.5, max_scale=1.5) == pytest.approx(0.5)
    assert volatility_target_scale(0.01, 1.0, min_scale=0.5, max_scale=1.5) == pytest.approx(1.5)


def test_vol_target_off_is_byte_identical() -> None:
    idea = TradeIdea(sl_distance=3.0, price=2650.0)
    base = evaluate(idea, equity=100_000.0, config=_cfg(), spec=_spec(), now=WED_15H)
    # realized vol supplied but the knob is unset -> inert.
    with_vol = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=WED_15H,
        realized_daily_vol_pct=5.0,
    )
    assert base == with_vol


def test_vol_target_scales_budget_when_enabled() -> None:
    idea = TradeIdea(sl_distance=3.0, price=2650.0)
    # target 1% / realized 2% -> scale 0.5 -> budget halves (1000 -> 500).
    res = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(volatilityTargetDailyPct=1.0, maxPositionPct=1000.0),
        spec=_spec(),
        now=WED_15H,
        realized_daily_vol_pct=2.0,
    )
    assert res.veto is None
    assert res.lots == pytest.approx(500.0 / 300.0, abs=0.011)
    # target 3% / realized 1% -> scale 2.0 -> budget doubles (1000 -> 2000).
    # maxPositionPct is raised so the notional ceiling does not mask the scale.
    up = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(volatilityTargetDailyPct=3.0, maxPositionPct=10_000.0),
        spec=_spec(),
        now=WED_15H,
        realized_daily_vol_pct=1.0,
    )
    assert up.veto is None
    assert up.lots == pytest.approx(2000.0 / 300.0, abs=0.011)


# --- Phase 5.3: fractional Kelly from the filter's P(win) ---


def test_kelly_fraction_from_pwin_math() -> None:
    # full Kelly = p - (1-p)/payoff; fraction of it, in percent, capped.
    assert kelly_fraction_from_pwin(0.5, payoff=2.0, cap_pct=100.0) == pytest.approx(6.25)
    assert kelly_fraction_from_pwin(0.4, payoff=2.0, kelly_fraction=1.0, cap_pct=100.0) == (
        pytest.approx(10.0)
    )
    # Default cap is 1% (roadmap 5.3: cap 0.5-1%).
    assert kelly_fraction_from_pwin(0.9, payoff=3.0) == 1.0


def test_kelly_fraction_from_pwin_edges() -> None:
    # Negative full Kelly floors at 0; p_win=0 is always 0.
    assert kelly_fraction_from_pwin(0.3, payoff=1.0) == 0.0
    assert kelly_fraction_from_pwin(0.0, payoff=2.0) == 0.0
    # p_win == 1 is the no-loss edge: capped, never infinite.
    assert kelly_fraction_from_pwin(1.0, payoff=2.0) == 1.0
    # Guards: bad payoff or out-of-range probability -> 0.
    assert kelly_fraction_from_pwin(0.6, payoff=0.0) == 0.0
    assert kelly_fraction_from_pwin(0.6, payoff=-1.0) == 0.0
    assert kelly_fraction_from_pwin(1.5, payoff=2.0) == 0.0
    assert kelly_fraction_from_pwin(-0.1, payoff=2.0) == 0.0


def test_kelly_from_pwin_off_by_default_is_byte_identical() -> None:
    idea = TradeIdea(sl_distance=3.0, price=2650.0)
    base = evaluate(idea, equity=100_000.0, config=_cfg(), spec=_spec(), now=WED_15H, p_win=0.35)
    explicit_off = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(kellyFromPwin=False),
        spec=_spec(),
        now=WED_15H,
        p_win=0.35,
    )
    assert base == explicit_off
    assert base.lots == pytest.approx(3.33)  # risk_cap=1% untouched


def test_kelly_from_pwin_scales_when_enabled() -> None:
    # p=0.35, payoff=2 -> full 0.025 -> 0.25*0.025*100 = 0.625% (below the 1% cap).
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(kellyFromPwin=True, riskReward=2.0, kellyFraction=0.25, maxPositionPct=1000.0),
        spec=_spec(),
        now=WED_15H,
        p_win=0.35,
    )
    assert res.veto is None
    assert res.lots == pytest.approx(625.0 / 300.0, abs=0.011)


def test_explicit_kelly_pct_wins_over_pwin_derivation() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(kellyFromPwin=True, riskReward=2.0, maxPositionPct=1000.0),
        spec=_spec(),
        now=WED_15H,
        p_win=0.35,  # would derive 0.625%
        kelly_pct=0.2,  # explicit wins
    )
    assert res.veto is None
    assert res.lots == pytest.approx(200.0 / 300.0, abs=0.011)


# --- Phase 5.4: per-direction / per-symbol caps + portfolio heat ---


def test_open_risk_usd_by_side_never_nets() -> None:
    long = _pos(ticket=1, side="long")
    short = _pos(ticket=2, side="short")
    by_side = open_risk_usd_by_side([long, short], {"XAUUSD-VIP": _spec()})
    assert by_side == {"long": 30.0, "short": 30.0}
    assert positions_by_symbol([long, short]) == {"XAUUSD-VIP": 2}


def test_per_direction_cap_is_direction_aware_and_off_by_default() -> None:
    idea = TradeIdea(sl_distance=3.0, price=2650.0, direction="long")
    # candidate risk 99 USD (from riskPerTradePct=0.1); each open ticket 30 USD.
    # cap 0.11% = 110 USD: a same-direction ticket (30+99=0.129%) trips; a
    # hedging short ticket (0+99=0.099%) does not.
    cfg = _cfg(riskPerTradePct=0.1, perDirectionOpenRiskCapPct=0.11, maxPositionPct=1000.0)
    tripped = evaluate(
        idea,
        equity=100_000.0,
        config=cfg,
        spec=_spec(),
        now=WED_15H,
        positions=[_pos(side="long")],
    )
    assert tripped.veto is not None
    assert tripped.veto.gate == "per_direction_risk"
    assert tripped.veto.observed == pytest.approx(129.0 / 100_000.0 * 100.0)
    assert tripped.veto.threshold == 0.11
    passed = evaluate(
        idea,
        equity=100_000.0,
        config=cfg,
        spec=_spec(),
        now=WED_15H,
        positions=[_pos(side="short")],
    )
    assert passed.veto is None
    # Off by default: same positions, knob absent -> no veto.
    off = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(riskPerTradePct=0.1, maxPositionPct=1000.0),
        spec=_spec(),
        now=WED_15H,
        positions=[_pos(side="long")],
    )
    assert off.veto is None


def test_portfolio_heat_cap_fires_incl_candidate_and_off_by_default() -> None:
    idea = TradeIdea(sl_distance=3.0, price=2650.0, direction="long")
    positions = [_pos(ticket=1, side="long"), _pos(ticket=2, side="short")]  # 60 USD
    # candidate 99 USD -> heat 159/100_000 = 0.159%; cap 0.15% trips. With
    # portfolioHeatPct set it REPLACES openRiskCapPct as the gate-4 threshold.
    cfg = _cfg(riskPerTradePct=0.1, portfolioHeatPct=0.15, maxPositionPct=1000.0)
    res = evaluate(
        idea, equity=100_000.0, config=cfg, spec=_spec(), now=WED_15H, positions=positions
    )
    assert res.veto is not None
    assert res.veto.gate == "portfolio_heat"
    assert res.veto.observed == pytest.approx(159.0 / 100_000.0 * 100.0)
    # Off by default.
    off = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(riskPerTradePct=0.1, maxPositionPct=1000.0),
        spec=_spec(),
        now=WED_15H,
        positions=positions,
    )
    assert off.veto is None


def test_portfolio_heat_replaces_gate4_threshold() -> None:
    # ``portfolioHeatPct`` IS the heat budget: it replaces the legacy
    # ``openRiskCapPct`` gate-4 threshold (they measure the same quantity), so a
    # heat cap looser than openRiskCapPct is reachable rather than masked. Here
    # openRiskCapPct=0.1 would veto, but heat=5.0 (the binding budget) allows the
    # 0.159% total.
    idea = TradeIdea(sl_distance=3.0, price=2650.0, direction="long")
    positions = [_pos(ticket=1, side="long"), _pos(ticket=2, side="short")]
    cfg = _cfg(riskPerTradePct=0.1, portfolioHeatPct=5.0, openRiskCapPct=0.1, maxPositionPct=1000.0)
    res = evaluate(
        idea, equity=100_000.0, config=cfg, spec=_spec(), now=WED_15H, positions=positions
    )
    assert res.veto is None
    # And when heat is the stricter budget it reports the heat gate.
    strict = _cfg(
        riskPerTradePct=0.1, portfolioHeatPct=0.05, openRiskCapPct=100.0, maxPositionPct=1000.0
    )
    res2 = evaluate(
        idea, equity=100_000.0, config=strict, spec=_spec(), now=WED_15H, positions=positions
    )
    assert res2.veto is not None
    assert res2.veto.gate == "portfolio_heat"


def test_max_positions_per_symbol_fires_and_off_by_default() -> None:
    idea = TradeIdea(sl_distance=3.0, price=2650.0, direction="long")
    cfg = _cfg(maxPositionsPerSymbol=1, maxPositionPct=1000.0)
    res = evaluate(
        idea, equity=100_000.0, config=cfg, spec=_spec(), now=WED_15H, positions=[_pos()]
    )
    assert res.veto is not None
    assert res.veto.gate == "max_symbol_positions"
    assert res.veto.observed == 1.0
    assert res.veto.threshold == 1.0
    off = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(maxPositionPct=1000.0),
        spec=_spec(),
        now=WED_15H,
        positions=[_pos()],
    )
    assert off.veto is None
    # A cap of 2 with one open ticket still allows the entry.
    allowed = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(maxPositionsPerSymbol=2, maxPositionPct=1000.0),
        spec=_spec(),
        now=WED_15H,
        positions=[_pos()],
    )
    assert allowed.veto is None


# --- Phase 5: every new knob unset == pre-change default, byte-for-byte ---


def test_phase5_all_knobs_off_is_byte_identical() -> None:
    idea = TradeIdea(sl_distance=3.0, price=2650.0, direction="long")
    positions = [_pos(), _pos(ticket=2, side="short")]
    # Pre-change shape: no Phase 5 keys at all.
    before = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(maxPositionPct=1000.0),
        spec=_spec(),
        now=WED_15H,
        positions=positions,
    )
    # Every Phase 5 knob present but at its off/unset value.
    off_cfg = _cfg(
        maxPositionPct=1000.0,
        volatilityTargetDailyPct=None,
        volTargetMinScale=0.25,
        volTargetMaxScale=2.0,
        kellyFromPwin=False,
        portfolioHeatPct=None,
        perDirectionOpenRiskCapPct=None,
        maxPositionsPerSymbol=None,
    )
    after = evaluate(
        idea,
        equity=100_000.0,
        config=off_cfg,
        spec=_spec(),
        now=WED_15H,
        positions=positions,
        realized_daily_vol_pct=None,
        p_win=None,
    )
    assert before == after
    assert before.veto is None and before.lots > 0.0


# --- Phase 7 primary weighting (bandit seam) ---


def test_primary_weight_off_by_default_is_byte_identical() -> None:
    # A multiplier supplied with the (default) off mode must change nothing.
    idea = TradeIdea(sl_distance=3.0, price=2650.0)
    before = evaluate(
        idea, equity=100_000.0, config=_cfg(), spec=_spec(), now=WED_15H
    )
    after = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(primaryWeightMode="off"),
        spec=_spec(),
        now=WED_15H,
        primary_multiplier=1.3,
    )
    assert before == after
    assert before.lots == pytest.approx(3.33)  # risk_cap=1% untouched


def test_primary_weight_none_is_byte_identical_when_mode_on() -> None:
    # An active mode with no multiplier supplied is still the pre-Phase-7 path.
    idea = TradeIdea(sl_distance=3.0, price=2650.0)
    before = evaluate(idea, equity=100_000.0, config=_cfg(), spec=_spec(), now=WED_15H)
    after = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(primaryWeightMode="size"),
        spec=_spec(),
        now=WED_15H,
        primary_multiplier=None,
    )
    assert before == after


def test_primary_weight_scales_when_enabled() -> None:
    # Boost: 3.33 * 1.3 = 4.329 -> floored to the 0.01 step.
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(primaryWeightMode="size", maxPositionPct=5000.0),
        spec=_spec(),
        now=WED_15H,
        primary_multiplier=1.3,
    )
    assert res.veto is None
    assert res.lots == pytest.approx(4.32)
    # Shrink: 3.33 * 0.5 = 1.665 -> floored to the 0.01 step.
    shrunk = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(primaryWeightMode="size"),
        spec=_spec(),
        now=WED_15H,
        primary_multiplier=0.5,
    )
    assert shrunk.veto is None
    assert shrunk.lots == pytest.approx(1.66)


def test_primary_weight_multiplier_one_is_byte_identical() -> None:
    idea = TradeIdea(sl_distance=3.0, price=2650.0)
    before = evaluate(idea, equity=100_000.0, config=_cfg(), spec=_spec(), now=WED_15H)
    after = evaluate(
        idea,
        equity=100_000.0,
        config=_cfg(primaryWeightMode="size"),
        spec=_spec(),
        now=WED_15H,
        primary_multiplier=1.0,
    )
    assert before == after


def test_primary_weight_nonpositive_multiplier_vetoes() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(primaryWeightMode="size"),
        spec=_spec(),
        now=WED_15H,
        primary_multiplier=0.0,
    )
    assert res.lots == 0.0
    assert res.veto is not None and res.veto.gate == "primary"


def test_primary_weight_boost_cannot_bypass_notional_cap() -> None:
    # A 1.5x boost resizes lots; gate 6 then re-checks the boosted notional and
    # vetoes, so weight can never push a trade past the notional guard.
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(primaryWeightMode="size", maxPositionPct=1000.0),
        spec=_spec(),
        now=WED_15H,
        primary_multiplier=1.5,
    )
    assert res.lots == 0.0
    assert res.veto is not None and res.veto.gate == "max_notional"


def test_primary_weight_nonfinite_multiplier_vetoes_not_raises() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(primaryWeightMode="size"),
        spec=_spec(),
        now=WED_15H,
        primary_multiplier=float("nan"),
    )
    assert res.lots == 0.0
    assert res.veto is not None and res.veto.gate == "primary"


