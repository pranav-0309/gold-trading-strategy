"""Unit tests for ``app.broker.clock`` — the boot-time broker-clock diagnostic."""

from app.broker.clock import ClockOffset, check_clock_offset


def test_unknown_skew_is_not_an_alarm() -> None:
    """An unmeasurable offset (absent or stale tick) yields None, never a warning."""
    assert check_clock_offset(skew_seconds=None, expected_hours=3.0) is None


def test_exact_match_is_ok() -> None:
    offset = check_clock_offset(skew_seconds=0.0, expected_hours=3.0)

    assert isinstance(offset, ClockOffset)
    assert offset.ok is True
    assert offset.observed_hours == 3.0
    assert offset.skew_minutes == 0


def test_server_one_hour_behind_reports_negative_skew() -> None:
    """Configured +3 but the server is effectively +2: one hour late, not ok."""
    offset = check_clock_offset(skew_seconds=-3600.0, expected_hours=3.0)

    assert offset is not None
    assert offset.skew_minutes == -60
    assert offset.ok is False
    assert offset.observed_hours == 2.0


def test_tolerance_boundary_is_inclusive() -> None:
    at_limit = check_clock_offset(skew_seconds=20 * 60, expected_hours=3.0)
    past_limit = check_clock_offset(skew_seconds=20.5 * 60, expected_hours=3.0)

    assert at_limit is not None and at_limit.ok is True
    assert past_limit is not None and past_limit.ok is False


def test_half_hour_server_offset_is_reported() -> None:
    """A half-hour server offset (some brokers) shows up as 0.5 observed hours."""
    offset = check_clock_offset(skew_seconds=30 * 60, expected_hours=0.0)

    assert offset is not None
    assert offset.observed_hours == 0.5
    assert offset.skew_minutes == 30
    assert offset.ok is False
