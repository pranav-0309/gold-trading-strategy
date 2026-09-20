"""RiskEngine sizing + six-gates tests (plan §5.1, §5.3, §12 rows)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.broker.base import PositionData, SymbolSpec
from app.risk.engine import (
    TradeIdea,
    evaluate,
    open_risk_usd,
    sl_distance_from_atr,
    tp_distance,
)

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
    # Empty config → all defaults incl. maxPositionPct=10 → capped to 0.03, no crash.
    assert res.veto is None
    assert res.lots == 0.03
