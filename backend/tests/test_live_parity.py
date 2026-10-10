"""Bar parity tests: pure polled-vs-stored comparison (plan §6 + §12 row).

No live MT5, no network, no database: every test compares scripted in-memory
series through the pure ``compare_bars`` plus the ``ParityTracker`` counter.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.broker.base import Bar
from app.live.parity import ParityResult, ParityTracker, compare_bars

T0 = 1_700_000_000
STEP = 900  # M15


def _bar(time: int, *, close: float = 2650.0, volume: int = 10) -> Bar:
    return Bar(
        time=time,
        open=close - 1.0,
        high=close + 1.0,
        low=close - 2.0,
        close=close,
        volume=volume,
    )


def _series() -> list[Bar]:
    return [_bar(T0 + index * STEP, close=2650.0 + index) for index in range(3)]


def test_identical_series_match() -> None:
    result = compare_bars(_series(), _series())
    assert result.match
    assert result.compared == 3
    assert result.mismatches == ()
    assert result.only_polled == ()
    assert result.only_stored == ()


def test_empty_series_match() -> None:
    result = compare_bars([], [])
    assert result.match
    assert result.compared == 0


def test_close_drift_flagged_with_fields() -> None:
    polled = _series()
    stored = [bar for bar in _series()]
    stored[1] = replace(stored[1], close=stored[1].close + 5.0)
    result = compare_bars(polled, stored)
    assert not result.match
    assert len(result.mismatches) == 1
    mismatch = result.mismatches[0]
    assert mismatch.time == T0 + STEP
    assert mismatch.fields == ("close",)


def test_multiple_divergent_fields_in_canonical_order() -> None:
    polled = _series()
    stored = [bar for bar in _series()]
    stored[0] = replace(stored[0], high=stored[0].high + 1.0, open=stored[0].open + 2.0)
    result = compare_bars(polled, stored)
    assert not result.match
    assert result.mismatches[0].fields == ("open", "high")


def test_volume_difference_is_not_divergence() -> None:
    """Stored volume is a sampled tick count; polled is MT5 tick_volume."""
    polled = _series()
    stored = [replace(bar, volume=bar.volume + 500) for bar in _series()]
    result = compare_bars(polled, stored)
    assert result.match
    assert result.mismatches == ()


def test_one_sided_bars_do_not_break_match() -> None:
    """The windows legitimately cover different ranges; coverage is reported."""
    polled = _series()
    stored = _series()[:2]
    result = compare_bars(polled, stored)
    assert result.match
    assert result.only_polled == (T0 + 2 * STEP,)
    assert result.only_stored == ()
    assert result.compared == 2


def test_stored_only_bars_reported_without_breaking_match() -> None:
    result = compare_bars(_series()[:1], _series())
    assert result.match
    assert result.only_stored == (T0 + STEP, T0 + 2 * STEP)


def test_tracker_trips_at_threshold_and_resets_on_match() -> None:
    tracker = ParityTracker(halt_after=3)
    mismatch = compare_bars(_series(), [replace(bar, close=0.0) for bar in _series()])
    assert not mismatch.match
    assert tracker.observe(mismatch) is False
    assert tracker.observe(mismatch) is False
    assert tracker.observe(mismatch) is True
    assert tracker.observe(ParityResult(compared=3)) is False
    assert tracker.consecutive_mismatches == 0
    assert tracker.observe(mismatch) is False


def test_tracker_halt_after_one_trips_immediately() -> None:
    tracker = ParityTracker(halt_after=1)
    mismatch = compare_bars(_series(), [replace(bar, close=0.0) for bar in _series()])
    assert tracker.observe(mismatch) is True


def test_tracker_rejects_non_positive_threshold() -> None:
    with pytest.raises(ValueError, match="halt_after"):
        ParityTracker(halt_after=0)


# ---------------------------------------------------------------------------
# Phase 2 regime gate: detector parity (bt_strategy path vs live scheduler path)
# ---------------------------------------------------------------------------


def _chop_h4(n: int = 65, base: float = 2000.0) -> list[Bar]:
    """Choppy H4 series that still clears the long EMA bias (ADX 100)."""
    bars: list[Bar] = []
    prev = base
    for index in range(n):
        close = base + index * 0.3 + (6.0 if index % 2 == 0 else -6.0)
        bars.append(
            Bar(
                time=index,
                open=prev,
                high=max(prev, close) + 3.0,
                low=min(prev, close) - 3.0,
                close=close,
                volume=1,
            )
        )
        prev = close
    return bars


def _h1_levels(n: int = 65) -> list[Bar]:
    bars: list[Bar] = []
    prev = 1995.0
    for index in range(n):
        frac = abs(((index % 20) - 10) / 10)
        close = 1995.0 + 10.0 * frac
        bars.append(
            Bar(
                time=index,
                open=prev,
                high=max(prev, close) + 1.0,
                low=min(prev, close) - 1.0,
                close=close,
                volume=1,
            )
        )
        prev = close
    return bars


def _m15_long_trigger() -> list[Bar]:
    bars: list[Bar] = []
    prev = 2000.0
    for index in range(15):
        close = prev + (1.0 if index % 2 == 0 else -1.0)
        bars.append(
            Bar(
                time=index,
                open=prev,
                high=max(prev, close) + 1.0,
                low=min(prev, close) - 1.0,
                close=close,
                volume=1,
            )
        )
        prev = close
    bars.append(Bar(time=15, open=1999.8, high=2001.0, low=1998.0, close=2000.2, volume=1))
    return bars


def _wavy_h4(n: int, step: float = 0.3, amp: float = 4.0, period: int = 8) -> list[Bar]:
    """A gently rising but oscillating H4 series that classifies RANGE.

    ``step`` keeps the long EMA bias while ``amp``/``period`` supply the chop
    (ADX below the range max), so both a long growing prefix and a short warmed
    window over its tail reach the same ``regime-range`` gate decision.
    """
    import math

    bars: list[Bar] = []
    prev = 2000.0
    for index in range(n):
        close = 2000.0 + index * step + amp * math.sin(2.0 * math.pi * index / period)
        bars.append(
            Bar(
                time=index,
                open=prev,
                high=max(prev, close) + 1.0,
                low=min(prev, close) - 1.0,
                close=close,
                volume=1,
            )
        )
        prev = close
    return bars


def test_regime_gate_default_off_is_byte_identical() -> None:
    """The default path is unchanged: an explicit default == the implicit one."""
    from dataclasses import astuple

    from app.strategy.detector import evaluate
    from app.strategy.params import StrategyParams

    h4, h1, m15 = _chop_h4(), _h1_levels(), _m15_long_trigger()
    implicit = evaluate(h4, h1, m15)
    explicit = evaluate(h4, h1, m15, StrategyParams())
    assert astuple(explicit) == astuple(implicit)
    assert implicit.setup is not None
    assert implicit.reasons == ("setup-ok",)


def test_regime_gate_blocks_range_with_reason() -> None:
    from app.strategy.detector import evaluate
    from app.strategy.params import StrategyParams

    h4, h1, m15 = _chop_h4(), _h1_levels(), _m15_long_trigger()
    result = evaluate(h4, h1, m15, StrategyParams(regime_gate_enabled=True))
    assert result.setup is None
    assert result.reasons == ("regime-range",)


def test_regime_gate_blocks_event_with_reason() -> None:
    from app.strategy.detector import evaluate
    from app.strategy.params import StrategyParams

    h4, h1, m15 = _chop_h4(), _h1_levels(), _m15_long_trigger()
    result = evaluate(
        h4,
        h1,
        m15,
        StrategyParams(regime_gate_enabled=True),
        event_windows=[(0, 1000)],
    )
    assert result.setup is None
    assert result.reasons == ("regime-event",)


def test_regime_gate_identical_for_backtest_and_live_windows() -> None:
    """Growing prefix (backtest) vs warmed window (live) over a shared tail.

    ``bt_strategy`` passes a growing ``h4[:end]`` prefix ending at the closed
    bar; ``scheduler`` passes a fixed-size warmed window ending at the same
    closed bar. Both must reach the identical gate decision on that shared tail
    bar — with the knob ON and real event windows supplied.
    """
    from app.strategy.detector import evaluate
    from app.strategy.params import StrategyParams

    params = StrategyParams(regime_gate_enabled=True)
    # A real event window far from the tail bar (an hour's guard band would
    # otherwise swallow it), so the tail classifies as RANGE, not an event.
    win = [(1_000_000, 1_000_100)]
    full_h4 = _wavy_h4(900)
    h1, m15 = _h1_levels(900), _m15_long_trigger()
    # Backtest: the full growing prefix ending at the shared closed tail bar.
    backtest = evaluate(full_h4, h1, m15, params, event_windows=win)
    # Live: a warmed fixed-size window ending at that same closed tail bar.
    live = evaluate(full_h4[-200:], h1[-200:], m15, params, event_windows=win)
    assert backtest.reasons == live.reasons
    assert backtest.setup is None
    assert backtest.reasons == ("regime-range",)


# ---------------------------------------------------------------------------
# Phase 2 rule parity: exhaustion gates, level gate, insufficient-inert,
# counter-trend (roadmap 2.6)
# ---------------------------------------------------------------------------


def _m15_short_trigger() -> list[Bar]:
    """Mirror of ``_m15_long_trigger``: a bearish rejection trigger bar."""
    bars: list[Bar] = []
    prev = 2000.0
    for index in range(15):
        close = prev + (1.0 if index % 2 == 0 else -1.0)
        bars.append(
            Bar(
                time=index,
                open=prev,
                high=max(prev, close) + 1.0,
                low=min(prev, close) - 1.0,
                close=close,
                volume=1,
            )
        )
        prev = close
    bars.append(Bar(time=15, open=2000.2, high=2002.0, low=1999.0, close=1999.8, volume=1))
    return bars


def test_exhaustion_gate_parity_backtest_vs_live_window() -> None:
    """The pre-existing exhaustion gates agree on the growing/ warmed windows."""
    from app.strategy.detector import evaluate
    from app.strategy.params import StrategyParams

    full_h4, full_h1 = _wavy_h4(900), _h1_levels(900)
    m15 = _m15_long_trigger()
    params = StrategyParams(require_new_high_bars=10)
    backtest = evaluate(full_h4, full_h1, m15, params)
    live = evaluate(full_h4[-200:], full_h1[-200:], m15, params)
    assert backtest.reasons == live.reasons
    assert backtest.setup is None
    assert backtest.reasons == ("no-new-extreme",)


def test_structure_reversal_gate_parity_backtest_vs_live_window() -> None:
    from app.strategy.detector import evaluate
    from app.strategy.params import StrategyParams

    full_h4, full_h1 = _wavy_h4(900), _h1_levels(900)
    m15 = _m15_long_trigger()
    params = StrategyParams(max_consecutive_lower_highs=3)
    backtest = evaluate(full_h4, full_h1, m15, params)
    live = evaluate(full_h4[-200:], full_h1[-200:], m15, params)
    assert backtest.reasons == live.reasons


def test_level_gate_parity_backtest_vs_live_window() -> None:
    """``reject_near_level_entries`` (tested swings) agrees across window shapes."""
    from app.strategy.detector import evaluate
    from app.strategy.params import StrategyParams

    full_h4, full_h1 = _wavy_h4(900), _h1_levels(900)
    m15 = _m15_long_trigger()
    params = StrategyParams(reject_near_level_entries=True, round_step=25.0)
    backtest = evaluate(full_h4, full_h1, m15, params)
    live = evaluate(full_h4[-200:], full_h1[-200:], m15, params)
    assert backtest.reasons == live.reasons


def test_insufficient_regime_is_inert_and_matches_live() -> None:
    """A too-short H4 window is INERT with the gate on: setup emitted, parity holds."""
    from dataclasses import astuple

    from app.strategy.detector import evaluate
    from app.strategy.params import StrategyParams

    short_h4 = _chop_h4(51)  # one bar short of regime's ``_h4_sufficient`` floor.
    h1, m15 = _h1_levels(), _m15_long_trigger()
    off = evaluate(short_h4, h1, m15)
    backtest = evaluate(short_h4, h1, m15, StrategyParams(regime_gate_enabled=True))
    live = evaluate(short_h4[-51:], h1[-51:], m15, StrategyParams(regime_gate_enabled=True))
    assert backtest.setup is not None
    assert backtest.reasons == ("setup-ok",)
    assert astuple(backtest) == astuple(live) == astuple(off)


def test_counter_trend_parity_backtest_vs_live_window() -> None:
    """The optional counter-trend path fires identically on both window shapes."""
    from app.strategy.detector import evaluate
    from app.strategy.params import StrategyParams

    full_h4, full_h1 = _wavy_h4(900), _h1_levels(900)
    m15 = _m15_short_trigger()
    params = StrategyParams(counter_trend_enabled=True, require_new_high_bars=10)
    backtest = evaluate(full_h4, full_h1, m15, params)
    live = evaluate(full_h4[-200:], full_h1[-200:], m15, params)
    assert backtest.reasons == live.reasons
    assert backtest.setup is not None
    assert backtest.setup.direction == "short"
    assert backtest.reasons == ("counter-trend-structure",)


def test_counter_trend_default_off_matches_wrong_bias_on_both_paths() -> None:
    """Knob off: the counter-bias bar reports ``wrong-bias`` on both shapes."""
    from app.strategy.detector import evaluate
    from app.strategy.params import StrategyParams

    full_h4, full_h1 = _wavy_h4(900), _h1_levels(900)
    m15 = _m15_short_trigger()
    params = StrategyParams(require_new_high_bars=10)  # counter_trend_enabled default False
    backtest = evaluate(full_h4, full_h1, m15, params)
    live = evaluate(full_h4[-200:], full_h1[-200:], m15, params)
    assert backtest.reasons == live.reasons
    assert backtest.setup is None
    assert backtest.reasons == ("wrong-bias",)
