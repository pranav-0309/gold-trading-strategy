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
