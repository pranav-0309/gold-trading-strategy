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
