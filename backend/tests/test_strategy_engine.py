"""Tests for the strategy engine: signals, position updates, dataclass shapes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import dataclasses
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


def _make_candles(closes: list) -> list:
    from mrg.strategy.engine import Candle
    base = datetime(2026, 8, 1, 0, 0, 0, tzinfo=timezone.utc)
    return [
        Candle(
            timestamp=base.replace(hour=(4 * i) % 24) + timedelta(hours=24 * (i // 6)),
            open=c, high=c, low=c, close=c, volume=100,
        )
        for i, c in enumerate(closes)
    ]


def _dummy_regime(state: str = "BULL"):
    from mrg.strategy.regime import RegimeEvaluation
    return RegimeEvaluation(
        state=state, tips_bullish=True, dxy_bullish=True, vix_bullish=True,
        persistent_days=2, tips_20d_change=0.0, dxy_50sma=100.0, vix_5d_change=0.0,
    )


def test_evaluate_signal_returns_none_in_bear() -> None:
    from mrg.strategy.engine import evaluate_signal

    candles = _make_candles([100.0] * 50 + [105.0])
    sig = evaluate_signal(
        candle=candles[-1], candle_history=candles,
        regime=_dummy_regime("BEAR"), upcoming_events=[],
    )
    assert sig is None


def test_evaluate_signal_returns_entry_on_donchian_breakout() -> None:
    from mrg.strategy.engine import evaluate_signal, SignalType, Side

    closes = [100.0] * 50 + [101.0]
    candles = _make_candles(closes)
    sig = evaluate_signal(
        candle=candles[-1], candle_history=candles,
        regime=_dummy_regime("BULL"), upcoming_events=[],
    )
    assert sig is not None
    assert sig.type is SignalType.ENTRY
    assert sig.side is Side.LONG
    assert sig.units is None
    assert sig.price == closes[-1]


def test_evaluate_signal_blocks_in_event_window() -> None:
    from datetime import timedelta
    from mrg.strategy.engine import evaluate_signal, Event

    closes = [100.0] * 50 + [101.0]
    candles = _make_candles(closes)
    upcoming = [
        Event(
            timestamp=candles[-1].timestamp + timedelta(hours=12),
            type="FOMC", name="FOMC",
        )
    ]
    sig = evaluate_signal(
        candle=candles[-1], candle_history=candles,
        regime=_dummy_regime("BULL"), upcoming_events=upcoming,
    )
    assert sig is None


def test_evaluate_signal_no_entry_when_no_breakout() -> None:
    from mrg.strategy.engine import evaluate_signal

    closes = [100.0] * 60
    candles = _make_candles(closes)
    sig = evaluate_signal(
        candle=candles[-1], candle_history=candles,
        regime=_dummy_regime("BULL"), upcoming_events=[],
    )
    assert sig is None


def test_evaluate_signal_allows_mixed_regime() -> None:
    from mrg.strategy.engine import evaluate_signal, SignalType

    closes = [100.0] * 50 + [101.0]
    candles = _make_candles(closes)
    sig = evaluate_signal(
        candle=candles[-1], candle_history=candles,
        regime=_dummy_regime("MIXED"), upcoming_events=[],
    )
    assert sig is not None
    assert sig.type is SignalType.ENTRY


def test_evaluate_signal_returns_none_when_regime_is_none() -> None:
    from mrg.strategy.engine import evaluate_signal

    closes = [100.0] * 50 + [101.0]
    candles = _make_candles(closes)
    sig = evaluate_signal(
        candle=candles[-1], candle_history=candles,
        regime=None, upcoming_events=[],
    )
    assert sig is None


def _open_position(units: int = 30, atr_at_entry: float = 10.0, age_candles: int = 0):
    from datetime import timedelta
    from mrg.strategy.engine import Position, Side

    base = datetime(2026, 8, 1, tzinfo=timezone.utc)
    return Position(
        id="p1", side=Side.LONG, original_units=units, remaining_units=units,
        entry_price=2000.0,
        entry_time=base - timedelta(hours=4 * age_candles),
        initial_stop=2000.0 - 1.5 * atr_at_entry,
        current_stop=2000.0 - 1.5 * atr_at_entry,
        trim_count=0, unrealized_pnl=0.0,
        atr_at_entry=atr_at_entry, current_atr=atr_at_entry,
        trailing_high=2000.0,
    )


def test_update_position_trim_1_at_plus_1_atr() -> None:
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=30, atr_at_entry=10.0)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2009.0, high=2011.0, low=2008.0, close=2010.5, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"))
    assert sig is not None
    assert sig.type is SignalType.TRIM_1
    assert new_pos.remaining_units == 20
    assert new_pos.trim_count == 1
    assert new_pos.current_stop == 2000.0


def test_update_position_stop_at_minus_1_5_atr() -> None:
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=30, atr_at_entry=10.0)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=1989.0, high=1990.0, low=1983.0, close=1984.5, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"))
    assert sig is not None
    assert sig.type is SignalType.STOP
    assert new_pos.remaining_units == 0


def test_update_position_does_not_trigger_on_close_above_stop() -> None:
    from mrg.strategy.engine import update_position, Candle

    pos = _open_position(units=30, atr_at_entry=10.0)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=1990.0, high=1992.0, low=1983.0, close=1990.0, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"))
    assert sig is None
    assert new_pos.remaining_units == 30


def test_update_position_time_stop_at_80_candles() -> None:
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=30, atr_at_entry=10.0, age_candles=80)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2005.0, high=2009.0, low=2004.0, close=2005.5, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"))
    assert sig is not None
    assert sig.type is SignalType.TIME_EXIT
    assert new_pos.remaining_units == 0


def test_update_position_regime_exit_on_bear() -> None:
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=30, atr_at_entry=10.0, age_candles=10)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2010.0, high=2011.0, low=2009.0, close=2010.5, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BEAR"))
    assert sig is not None
    assert sig.type is SignalType.REGIME_EXIT
    assert new_pos.remaining_units == 0


def test_update_position_small_account_tp_at_1x_atr() -> None:
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=10, atr_at_entry=10.0, age_candles=10)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2009.0, high=2011.0, low=2008.0, close=2010.5, volume=10,
    )
    new_pos, sig = update_position(
        pos, candle, regime=_dummy_regime("BULL"), mode="small_account"
    )
    assert sig is not None
    assert sig.type is SignalType.TIME_EXIT
    assert new_pos.remaining_units == 0


def test_update_position_no_signal_when_idle() -> None:
    from mrg.strategy.engine import update_position, Candle

    pos = _open_position(units=30, atr_at_entry=10.0, age_candles=10)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2003.0, high=2004.0, low=2002.0, close=2003.5, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"))
    assert sig is None
    assert new_pos.remaining_units == 30


def test_update_position_trim_2_at_plus_2_atr() -> None:
    """After trim 1, candle high >= trim2_level triggers trim 2."""
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=30, atr_at_entry=10.0, age_candles=5)
    pos = dataclasses.replace(pos, trim_count=1, remaining_units=20,
                               current_stop=2000.0)  # already trimmed
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2019.0, high=2021.0, low=2018.0, close=2020.5, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"))
    assert sig is not None
    assert sig.type is SignalType.TRIM_2
    assert new_pos.remaining_units == 10  # 20 // 2 = 10
    assert new_pos.trim_count == 2
    assert new_pos.current_stop == 2000.0 + 1 * 10  # entry + 1 ATR


def test_update_position_trailing_stop_trigger() -> None:
    """After trim 2, chandelier trail ratchets; close below new stop fires STOP."""
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=30, atr_at_entry=10.0, age_candles=15)
    pos = dataclasses.replace(pos, trim_count=2, remaining_units=10,
                               current_stop=2005.0, trailing_high=2020.0,
                               current_atr=10.0)
    # New high at 2030, trailing stop = 2030 - 2*10 = 2010 (ratchets up from 2005)
    # Close at 2008 triggers trailing stop
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2025.0, high=2030.0, low=2007.0, close=2008.0, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"),
                                    atr_current=10.0)
    assert sig is not None
    assert sig.type is SignalType.STOP
    assert new_pos.remaining_units == 0


def test_update_position_trailing_stop_ratchet_no_trigger() -> None:
    """Chandelier trail ratchets up but close stays above new stop — no exit."""
    from mrg.strategy.engine import update_position, Candle

    pos = _open_position(units=30, atr_at_entry=10.0, age_candles=15)
    pos = dataclasses.replace(pos, trim_count=2, remaining_units=10,
                               current_stop=2005.0, trailing_high=2020.0,
                               current_atr=10.0)
    # New high at 2030, trailing stop = 2030 - 2*10 = 2010
    # Close at 2012 stays above 2010
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2025.0, high=2030.0, low=2028.0, close=2029.0, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"),
                                    atr_current=10.0)
    assert sig is None
    assert new_pos.current_stop == 2010.0  # ratcheted from 2005
    assert new_pos.trailing_high == 2030.0


def test_update_position_small_account_stop_trigger() -> None:
    """Small-account stop fires when close <= current_stop."""
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=10, atr_at_entry=10.0, age_candles=5)
    # initial_stop = current_stop = 2000 - 1.5*10 = 1985
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=1989.0, high=1990.0, low=1983.0, close=1984.5, volume=10,
    )
    new_pos, sig = update_position(
        pos, candle, regime=_dummy_regime("BULL"), mode="small_account"
    )
    assert sig is not None
    assert sig.type is SignalType.STOP
    assert new_pos.remaining_units == 0

