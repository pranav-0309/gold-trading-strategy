"""Tests for the strategy engine: signals, position updates, dataclass shapes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from mrg.strategy.engine import (
    Candle,
    Event,
    Position,
    Side,
    Signal,
    SignalType,
    PositionState,
    Trade,
)


def test_side_enum_values() -> None:
    assert Side.LONG.value == "LONG"
    assert Side.SHORT.value == "SHORT"


def test_signal_type_enum_values() -> None:
    expected = {"ENTRY", "TRIM_1", "TRIM_2", "STOP", "TIME_EXIT", "REGIME_EXIT"}
    assert {s.name for s in SignalType} == expected


def test_position_state_enum_values() -> None:
    expected = {"FLAT", "LONG_TRIM_0", "LONG_TRIM_1", "LONG_TRIM_2", "LONG_TRAILING"}
    assert {s.name for s in PositionState} == expected


def test_signal_type_string_values() -> None:
    assert SignalType.ENTRY.value == "ENTRY"
    assert SignalType.TRIM_1.value == "TRIM_1"
    assert SignalType.TRIM_2.value == "TRIM_2"
    assert SignalType.STOP.value == "STOP"
    assert SignalType.TIME_EXIT.value == "TIME_EXIT"
    assert SignalType.REGIME_EXIT.value == "REGIME_EXIT"


def test_position_state_string_values() -> None:
    assert PositionState.FLAT.value == "FLAT"
    assert PositionState.LONG_TRIM_0.value == "LONG_TRIM_0"
    assert PositionState.LONG_TRIM_1.value == "LONG_TRIM_1"
    assert PositionState.LONG_TRIM_2.value == "LONG_TRIM_2"
    assert PositionState.LONG_TRAILING.value == "LONG_TRAILING"


def test_candle_is_frozen() -> None:
    c = Candle(
        timestamp=datetime(2026, 8, 1, 0, 0, 0, tzinfo=timezone.utc),
        open=1.0, high=2.0, low=0.5, close=1.5, volume=10,
    )
    with pytest.raises(Exception):
        c.close = 99.0  # type: ignore[misc]


def test_event_shape() -> None:
    e = Event(timestamp=datetime(2026, 8, 1, 0, 0, 0, tzinfo=timezone.utc),
              type="FOMC", name="FOMC Statement")
    assert e.type == "FOMC"


def test_position_required_fields() -> None:
    p = Position(
        id="p1", side=Side.LONG, original_units=10, remaining_units=10,
        entry_price=100.0, entry_time=datetime(2026, 8, 1, tzinfo=timezone.utc),
        initial_stop=95.0, current_stop=95.0, trim_count=0,
        unrealized_pnl=0.0, atr_at_entry=2.0, current_atr=2.0, trailing_high=100.0,
    )
    assert p.remaining_units == 10
    assert p.trim_count == 0


def test_trade_required_fields() -> None:
    t = Trade(
        id="t1", position_id="p1",
        opened_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        closed_at=datetime(2026, 8, 2, tzinfo=timezone.utc),
        side=Side.LONG, units=3, entry_price=100.0, exit_price=103.0,
        pnl=9.0, fees=0.0, r_multiple=1.5,
        regime_at_entry="BULL", regime_at_exit="BULL",
        exit_reason=SignalType.TRIM_1,
    )
    assert t.pnl == 9.0
    assert t.exit_reason is SignalType.TRIM_1


def test_position_is_mutable() -> None:
    p = Position(
        id="p1", side=Side.LONG, original_units=10, remaining_units=10,
        entry_price=100.0, entry_time=datetime(2026, 8, 1, tzinfo=timezone.utc),
        initial_stop=95.0, current_stop=95.0, trim_count=0,
        unrealized_pnl=0.0, atr_at_entry=2.0, current_atr=2.0, trailing_high=100.0,
    )
    p.current_stop = 96.0
    p.remaining_units = 7
    assert p.current_stop == 96.0
    assert p.remaining_units == 7


def test_event_is_frozen() -> None:
    e = Event(timestamp=datetime(2026, 8, 1, tzinfo=timezone.utc),
              type="FOMC", name="FOMC Statement")
    with pytest.raises(Exception):
        e.name = "Changed"  # type: ignore[misc]


def test_signal_is_frozen() -> None:
    s = Signal(
        type=SignalType.ENTRY, side=Side.LONG,
        timestamp=datetime(2026, 8, 1, tzinfo=timezone.utc),
        price=100.0, units=10, reason="breakout",
        context={"atr": 2.0},
    )
    with pytest.raises(Exception):
        s.reason = "changed"  # type: ignore[misc]


def test_signal_can_be_constructed_with_context() -> None:
    s = Signal(
        type=SignalType.ENTRY, side=Side.LONG,
        timestamp=datetime(2026, 8, 1, tzinfo=timezone.utc),
        price=100.0, units=10, reason="breakout",
        context={"atr": 2.0, "donchian": 102.0},
    )
    assert s.context["atr"] == 2.0
    assert s.context["donchian"] == 102.0


def test_trade_is_frozen() -> None:
    t = Trade(
        id="t1", position_id="p1",
        opened_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        closed_at=datetime(2026, 8, 2, tzinfo=timezone.utc),
        side=Side.LONG, units=3, entry_price=100.0, exit_price=103.0,
        pnl=9.0, fees=0.0, r_multiple=1.5,
        regime_at_entry="BULL", regime_at_exit="BULL",
        exit_reason=SignalType.TRIM_1,
    )
    with pytest.raises(Exception):
        t.pnl = 999.0  # type: ignore[misc]


def test_compute_position_size_uses_overridden_risk_pct() -> None:
    from mrg.strategy.engine import compute_position_size

    units = compute_position_size(
        account_equity=100_000.0, atr=40.0, regime="BULL", mode="full", risk_pct=0.005
    )
    assert units == 8


def test_compute_position_size_none_risk_uses_default() -> None:
    from mrg.strategy.engine import compute_position_size
    units = compute_position_size(100_000.0, 40.0, regime="BULL", mode="full", risk_pct=None)
    assert units == 16


def test_compute_position_size_rejects_non_positive_risk_pct() -> None:
    from mrg.strategy.engine import compute_position_size
    assert compute_position_size(100_000.0, 40.0, regime="BULL", mode="full", risk_pct=0.0) == 0
    assert compute_position_size(100_000.0, 40.0, regime="BULL", mode="full", risk_pct=-0.005) == 0


def test_donchian_high_excludes_current_candle() -> None:
    from mrg.strategy.indicators import OHLCCandle, donchian_high

    candles = [
        OHLCCandle(timestamp=i, open=100 + i, high=100 + i, low=100 + i, close=100 + i)
        for i in range(10)
    ]
    assert donchian_high(candles, period=5, include_current=False) == 108


def test_donchian_high_include_current() -> None:
    from mrg.strategy.indicators import OHLCCandle, donchian_high

    candles = [
        OHLCCandle(timestamp=i, open=100 + i, high=100 + i, low=100 + i, close=100 + i)
        for i in range(10)
    ]
    assert donchian_high(candles, period=5, include_current=True) == 109


def test_in_event_window_blocks_within_24h() -> None:
    from mrg.strategy.engine import in_event_window, Event

    candle_ts = datetime(2026, 8, 1, 12, 0, 0, tzinfo=timezone.utc)
    event_ts = datetime(2026, 8, 1, 18, 0, 0, tzinfo=timezone.utc)
    upcoming = [Event(timestamp=event_ts, type="FOMC", name="FOMC Statement")]
    assert in_event_window(candle_ts, upcoming, hours_before=24) is True


def test_in_event_window_allows_far_away_events() -> None:
    from mrg.strategy.engine import in_event_window, Event

    candle_ts = datetime(2026, 8, 1, 12, 0, 0, tzinfo=timezone.utc)
    event_ts = datetime(2026, 8, 3, 12, 0, 0, tzinfo=timezone.utc)
    upcoming = [Event(timestamp=event_ts, type="FOMC", name="FOMC")]
    assert in_event_window(candle_ts, upcoming, hours_before=24) is False


def test_in_event_window_excludes_event_at_candle_ts() -> None:
    """An event that already happened at candle_ts is excluded (no look-ahead)."""
    from mrg.strategy.engine import Event, in_event_window

    candle_ts = datetime(2026, 8, 1, 12, 0, 0, tzinfo=timezone.utc)
    upcoming = [Event(timestamp=candle_ts, type="FOMC", name="FOMC")]
    assert in_event_window(candle_ts, upcoming, hours_before=24) is False


def test_in_event_window_includes_event_at_window_end() -> None:
    """An event exactly at candle_ts + 24h is included (closed right edge)."""
    from mrg.strategy.engine import Event, in_event_window

    candle_ts = datetime(2026, 8, 1, 12, 0, 0, tzinfo=timezone.utc)
    event_ts = candle_ts + timedelta(hours=24)
    upcoming = [Event(timestamp=event_ts, type="FOMC", name="FOMC")]
    assert in_event_window(candle_ts, upcoming, hours_before=24) is True

