"""Fixture tests for the Phase 2 causal regime classifier (``app.strategy.regime``).

Every expectation is hand-computed from the bar series in the test; the module
is exercised as a pure function (no IO, no clock). Covers: trend when ADX and
EMA separation are sustained; range when ADX is low; high-vol event from a
calendar window and from an ATR spike; event precedence over trend; the
short-input fallback; plus ``RegimeParams`` validation.
"""

from __future__ import annotations

import pytest

from app.broker.base import Bar
from app.strategy.regime import Regime, RegimeParams, classify_regime

_HIGH = 102.0
_LOW = 98.0


def _bar(idx: int, price: float = 100.0) -> Bar:
    return Bar(time=idx, open=price, high=_HIGH, low=_LOW, close=price, volume=1)


def _flat_bars(n: int) -> list[Bar]:
    """``n`` identical bars: TR = 4 each, no directional movement (ADX = 0)."""
    return [_bar(i) for i in range(n)]


def _trend_h4() -> list[Bar]:
    """52 H4 bars closing 400..451 (high/low = close +/-1): ADX 100, ATR 2.

    EMA-fast = 441.5 and EMA-slow = 426.5, so the separation is 15/2 = 7.5 ATR,
    far above the 0.5 default.
    """
    bars: list[Bar] = []
    for i in range(52):
        close = 400.0 + i
        bars.append(
            Bar(time=i, open=close, high=close + 1.0, low=close - 1.0, close=close, volume=1)
        )
    return bars


def test_trend_when_adx_high_and_separation_sustained() -> None:
    result = classify_regime(_trend_h4(), [], _flat_bars(30))
    assert result.regime is Regime.TREND
    assert result.detail == "adx-and-separation"
    assert result.adx == pytest.approx(100.0, abs=1e-6)
    assert result.ema_separation_atr == pytest.approx(7.5, abs=1e-9)


def test_trend_requires_all_confirm_bars() -> None:
    # 52 bars is enough EMA-slow values for the default 3 confirm bars, but with
    # trend_confirm_bars=8 the trend check needs 50+8-1=57 bars, so this window
    # is correctly insufficient-data (previously mislabelled "default").
    result = classify_regime(
        _trend_h4(), [], _flat_bars(30), params=RegimeParams(trend_confirm_bars=8)
    )
    assert result.regime is Regime.RANGE
    assert result.detail == "insufficient-data"


def test_range_when_adx_low() -> None:
    result = classify_regime(_flat_bars(60), [], _flat_bars(30))
    assert result.regime is Regime.RANGE
    assert result.detail == "adx-below-range-max"
    assert result.adx == pytest.approx(0.0, abs=1e-9)


def test_high_vol_event_inside_calendar_window() -> None:
    now = 1_000_000
    result = classify_regime(
        _flat_bars(60), [], _flat_bars(30), now_s=now, event_windows=[(now - 100, now + 100)]
    )
    assert result.regime is Regime.HIGH_VOL_EVENT
    assert result.detail == "event-window"
    assert result.minutes_to_event == pytest.approx(0.0)


def test_high_vol_event_from_atr_percentile_spike() -> None:
    # Window 99 values of ATR 4 then a final TR of 50 -> current ATR 26 is the
    # max, so the percentile is 1.0 >= 0.9.
    m15 = _flat_bars(99)
    m15.append(Bar(time=99, open=100.0, high=150.0, low=100.0, close=100.0, volume=1))
    result = classify_regime(_flat_bars(60), [], m15)
    assert result.regime is Regime.HIGH_VOL_EVENT
    assert result.detail == "atr-spike"
    assert result.atr_percentile is not None
    assert result.atr_percentile >= 0.9


def test_event_precedence_over_trend() -> None:
    now = 2_000_000
    result = classify_regime(
        _trend_h4(), [], _flat_bars(30), now_s=now, event_windows=[(now, now + 60)]
    )
    assert result.regime is Regime.HIGH_VOL_EVENT
    assert result.detail == "event-window"


def test_short_input_returns_range() -> None:
    result = classify_regime([], [], [])
    assert result.regime is Regime.RANGE
    assert result.detail == "insufficient-data"
    assert result.adx is None
    assert result.atr_percentile is None
    assert result.ema_separation_atr is None
    assert result.minutes_to_event is None


def test_insufficient_data_never_raises_but_short_m15_range() -> None:
    # Enough H4 for a trend but only two M15 bars (< atr_period) -> RANGE.
    result = classify_regime(_trend_h4(), [], _flat_bars(2))
    assert result.regime is Regime.RANGE
    assert result.detail == "insufficient-data"


def test_minutes_to_event_guard_distance() -> None:
    # now_s is 30 minutes before a window start; guard is 60 minutes so this is
    # still an event, and minutes_to_event reports the 30-minute distance.
    now = 3_000_000
    start = now + 30 * 60
    result = classify_regime(
        _flat_bars(60), [], _flat_bars(30), now_s=now, event_windows=[(start, start + 60)]
    )
    assert result.regime is Regime.HIGH_VOL_EVENT
    assert result.minutes_to_event == pytest.approx(30.0)


def test_range_params_validation() -> None:
    with pytest.raises(ValueError):
        RegimeParams(ema_slow=10, ema_fast=20)
    with pytest.raises(ValueError):
        RegimeParams(trend_adx_min=101.0)
    with pytest.raises(ValueError):
        RegimeParams(event_atr_percentile=0.0)
    with pytest.raises(ValueError):
        RegimeParams(atr_lookback=0)
    with pytest.raises(ValueError):
        RegimeParams(event_guard_minutes=-1.0)


def test_h4_boundary_insufficient_before_confirm_bars() -> None:
    # ``_trend_check`` needs ``trend_confirm_bars`` EMA-slow values, so the
    # series must hold ``ema_slow + trend_confirm_bars - 1`` (= 52) bars; a
    # 50/51-bar window must read ``insufficient-data``, never ``default``.
    for n in (49, 50, 51):
        result = classify_regime(_trend_h4()[:n], [], _flat_bars(30))
        assert result.regime is Regime.RANGE
        assert result.detail == "insufficient-data"
    # 52 bars is the first window that can classify the sustained trend.
    result = classify_regime(_trend_h4()[:52], [], _flat_bars(30))
    assert result.regime is Regime.TREND
    assert result.detail == "adx-and-separation"
