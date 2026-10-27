"""Near-target give-back exit: arming, retrace, and the safety guards."""

from __future__ import annotations

from app.broker.base import PositionData
from app.live.lifecycle import LifecycleConfig, LifecycleManager


def _manager(arm: float | None, give: float | None) -> LifecycleManager:
    mgr = object.__new__(LifecycleManager)
    mgr._config = LifecycleConfig(tp_giveback_arm_r=arm, tp_giveback_r=give)
    mgr._excursion = {}
    return mgr


def _position(side: str = "short") -> PositionData:
    short = side == "short"
    return PositionData(
        ticket=7,
        symbol="XAUUSD-VIP",
        side=side,  # type: ignore[arg-type]
        volume=0.36,
        price_open=4131.30,
        sl=4141.34 if short else 4121.26,
        tp=4111.22 if short else 4151.38,
        time_ms=1792598400000,
        profit=0.0,
        swap=0.0,
    )


def _leg(side: str = "short") -> dict[str, object]:
    short = side == "short"
    return {
        "ticket": "7",
        "direction": side,
        "entry": 4131.30,
        "sl": 4141.34 if short else 4121.26,
        "tp": 4111.22 if short else 4151.38,
        "riskInputs": {"atr": 6.69, "slDistance": 10.04},
    }


def _quote(price: float) -> dict[str, tuple[float, float]]:
    return {"XAUUSD-VIP": (price, price)}


def test_disabled_when_either_knob_is_unset() -> None:
    for arm, give in ((None, 0.3), (0.2, None), (None, None)):
        mgr = _manager(arm, give)
        mgr._excursion["7"] = 4111.64  # 0.04R from TP
        assert mgr._tp_give_back(_position(), _leg(), _quote(4120.0)) is False


def test_never_fires_before_the_target_is_close() -> None:
    mgr = _manager(0.20, 0.30)
    # best is 4131.30 - 8.03 = 1.2R in; 0.8R still to go -> not armed
    mgr._excursion["7"] = 4119.27
    assert mgr._tp_give_back(_position(), _leg(), _quote(4128.0)) is False


def test_armed_but_retrace_is_too_small() -> None:
    mgr = _manager(0.20, 0.30)
    mgr._excursion["7"] = 4111.64  # 0.04R from TP -> armed
    # retrace = (4113.6 - 4111.64)/10.04 = 0.195R < 0.30R
    assert mgr._tp_give_back(_position(), _leg(), _quote(4113.6)) is False


def test_fires_at_the_configured_retrace() -> None:
    mgr = _manager(0.20, 0.30)
    mgr._excursion["7"] = 4111.64
    # retrace = (4114.7 - 4111.64)/10.04 = 0.305R >= 0.30R
    assert mgr._tp_give_back(_position(), _leg(), _quote(4114.7)) is True


def test_long_side_is_mirrored() -> None:
    mgr = _manager(0.20, 0.30)
    mgr._excursion["7"] = 4151.0  # 0.04R from the long TP
    assert mgr._tp_give_back(_position("long"), _leg("long"), _quote(4147.9)) is True
    assert mgr._tp_give_back(_position("long"), _leg("long"), _quote(4151.5)) is False


def test_missing_risk_or_excursion_holds() -> None:
    mgr = _manager(0.20, 0.30)
    mgr._excursion["7"] = 4111.64
    leg = _leg()
    leg.pop("riskInputs")
    leg.pop("sl")  # no frozen basis either -> risk unknown
    assert mgr._tp_give_back(_position(), leg, _quote(4114.7)) is False

    mgr._excursion.clear()
    assert mgr._tp_give_back(_position(), _leg(), _quote(4114.7)) is False


def test_missing_quote_holds() -> None:
    mgr = _manager(0.20, 0.30)
    mgr._excursion["7"] = 4111.64
    assert mgr._tp_give_back(_position(), _leg(), {}) is False


def test_it_never_moves_the_stop() -> None:
    """The rule may only close; a widening attempt is impossible by construction."""
    mgr = _manager(0.20, 0.30)
    mgr._excursion["7"] = 4111.64
    position = _position()
    leg = _leg()
    before = (position.sl, leg["sl"], leg["entry"], leg["tp"])
    assert mgr._tp_give_back(position, leg, _quote(4114.7)) is True
    assert (position.sl, leg["sl"], leg["entry"], leg["tp"]) == before


def test_config_rejects_nonsense_values() -> None:
    import pytest

    with pytest.raises(ValueError):
        LifecycleConfig(tp_giveback_arm_r=-0.1, tp_giveback_r=0.3)
    with pytest.raises(ValueError):
        LifecycleConfig(tp_giveback_arm_r=0.2, tp_giveback_r=0.0)


def _miss_position() -> PositionData:
    """The 2026-10-27 short: entry 4005.04, SL 4014.6033, TP 3986.4235."""
    return PositionData(
        ticket=864466991,
        symbol="XAUUSD-VIP",
        side="short",
        volume=0.37,
        price_open=4005.04,
        sl=4014.603260716096,
        tp=3986.423478567808,
        time_ms=1793079001319,
        profit=0.0,
        swap=0.0,
    )


def _miss_leg() -> dict[str, object]:
    return {
        "ticket": "864466991",
        "direction": "short",
        "entry": 4005.04,
        "sl": 4014.603260716096,
        "tp": 3986.423478567808,
        "riskInputs": {"atr": 6.85, "slDistance": 9.5633},
    }


def test_arm_032_catches_the_0304r_miss_that_020_missed() -> None:
    # Best print 3989.33 leaves (3989.33 - 3986.4235) / 9.5633 = 0.304R to TP.
    best = 3989.33
    # Retrace (3991.30 - 3989.33) / 9.5633 = 0.206R >= 0.20R.
    arm_32 = _manager(0.32, 0.20)
    arm_32._excursion["864466991"] = best
    assert arm_32._tp_give_back(_miss_position(), _miss_leg(), _quote(3991.30)) is True

    arm_20 = _manager(0.20, 0.20)
    arm_20._excursion["864466991"] = best
    assert arm_20._tp_give_back(_miss_position(), _miss_leg(), _quote(3991.30)) is False


def test_broker_tp_wins_over_the_frozen_leg() -> None:
    from dataclasses import replace

    mgr = _manager(0.20, 0.30)
    mgr._excursion["7"] = 4111.64  # 0.04R from the broker TP
    position = _position()
    leg = _leg()
    leg["tp"] = 4100.0  # stale frozen target: 1.16R away
    assert mgr._tp_give_back(position, leg, _quote(4114.7)) is True
    # no broker TP -> fall back to the frozen leg -> not armed
    assert mgr._tp_give_back(replace(position, tp=0.0), leg, _quote(4114.7)) is False


def test_risk_uses_entry_to_initial_stop_not_the_prefill_proposal() -> None:
    # Fill-based risk 10.0; the pre-fill proposal says 5.0. Best leaves 3.0 to
    # TP (0.30R actual, 0.60R on the proposal), so only the fill basis arms.
    position = PositionData(
        ticket=8,
        symbol="XAUUSD-VIP",
        side="short",
        volume=0.1,
        price_open=100.0,
        sl=110.0,
        tp=90.0,
        time_ms=0,
        profit=0.0,
        swap=0.0,
    )
    leg: dict[str, object] = {
        "ticket": "8",
        "direction": "short",
        "entry": 100.0,
        "sl": 110.0,
        "tp": 90.0,
        "riskInputs": {"slDistance": 5.0},
    }
    mgr = _manager(0.32, 0.20)
    mgr._excursion["8"] = 93.0
    assert mgr._tp_give_back(position, leg, _quote(95.5)) is True


def test_st_legs_are_never_touched() -> None:
    from app.session_transition.strategy import ST_METHOD

    mgr = _manager(0.20, 0.30)
    mgr._excursion["7"] = 4111.64
    leg = _leg()
    leg["method"] = ST_METHOD
    assert mgr._tp_give_back(_position(), leg, _quote(4114.7)) is False


async def test_st_legs_never_trail() -> None:
    from app.session_transition.strategy import ST_METHOD

    mgr = object.__new__(LifecycleManager)
    leg = _leg()
    leg["method"] = ST_METHOD
    assert await mgr._trail_one(_position(), leg, _quote(4114.7), now_ms=0) == "held"
