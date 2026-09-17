"""Calendar → blocked-window tests (plan §6.1 windows + §12 Calendar row).

Verifies the window math, the reason strings, the exact shape the Phase 3
``risk/session.py`` seam accepts (via ``entry_allowed``), and the fail-closed
stale/unreachable degradation path.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.news.calendar import HighImpactEvent
from app.news.windows import (
    CalendarSnapshot,
    WindowsConfig,
    evaluate_calendar,
    events_to_blocked_windows,
)
from app.risk.session import BlockedWindow, entry_allowed


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def _event(title: str = "FOMC Statement", hour: int = 12, minute: int = 30) -> HighImpactEvent:
    return HighImpactEvent(
        title=title,
        country="USD",
        start_utc=_utc(2026, 9, 16, hour, minute),
        impact="High",
        forecast="",
        previous="",
        is_gold_critical=True,
    )


def test_default_window_is_pm30_around_release() -> None:
    (window,) = events_to_blocked_windows([_event()])
    assert window.start == _utc(2026, 9, 16, 12, 0)
    assert window.end == _utc(2026, 9, 16, 13, 0)


def test_reason_names_the_event() -> None:
    (window,) = events_to_blocked_windows([_event("CPI m/m")])
    assert "CPI m/m" in window.reason
    assert "USD" in window.reason


def test_windows_are_blockedwindow_shape() -> None:
    windows = events_to_blocked_windows([_event(), _event("NFP", 18, 0)])
    assert all(isinstance(window, BlockedWindow) for window in windows)
    assert len(windows) == 2


def test_entry_allowed_inside_window_blocked() -> None:
    windows = events_to_blocked_windows([_event()])
    allowed, reason = entry_allowed(_utc(2026, 9, 16, 12, 15), blocked_windows=windows)
    assert allowed is False
    assert reason is not None and "FOMC Statement" in reason


def test_entry_allowed_window_boundaries_inclusive() -> None:
    windows = events_to_blocked_windows([_event()])
    for ts in (_utc(2026, 9, 16, 12, 0), _utc(2026, 9, 16, 13, 0)):
        allowed, _ = entry_allowed(ts, blocked_windows=windows)
        assert allowed is False
    allowed, _ = entry_allowed(_utc(2026, 9, 16, 13, 0, 1), blocked_windows=windows)
    assert allowed is True


def test_entry_allowed_outside_window() -> None:
    windows = events_to_blocked_windows([_event()])
    allowed, _ = entry_allowed(_utc(2026, 9, 16, 15, 0), blocked_windows=windows)
    assert allowed is True


def test_custom_before_after_minutes() -> None:
    (window,) = events_to_blocked_windows([_event()], before_minutes=15, after_minutes=45)
    assert window.start == _utc(2026, 9, 16, 12, 15)
    assert window.end == _utc(2026, 9, 16, 13, 15)


def test_evaluate_fresh_with_no_events_is_not_stale() -> None:
    # Empty headlines/windows never block: fresh fetch, zero events → clean.
    snapshot = evaluate_calendar([], as_of=_utc(2026, 9, 16, 11, 0), now=_utc(2026, 9, 16, 12, 0))
    assert snapshot.calendar_stale is False
    assert snapshot.degraded_reason is None
    assert snapshot.windows == ()
    assert snapshot.event_count == 0


def test_evaluate_fresh_with_events() -> None:
    snapshot = evaluate_calendar(
        [_event()], as_of=_utc(2026, 9, 16, 11, 0), now=_utc(2026, 9, 16, 12, 0)
    )
    assert snapshot.calendar_stale is False
    assert len(snapshot.windows) == 1
    assert snapshot.as_of == _utc(2026, 9, 16, 11, 0)
    assert snapshot.event_count == 1
    assert isinstance(snapshot, CalendarSnapshot)


def test_evaluate_missing_fetch_is_fail_closed_stale() -> None:
    snapshot = evaluate_calendar([], as_of=None, now=_utc(2026, 9, 16, 12, 0))
    assert snapshot.calendar_stale is True
    assert snapshot.degraded_reason is not None and "unreachable" in snapshot.degraded_reason
    assert snapshot.windows == ()


def test_evaluate_stale_cache_keeps_last_known_windows() -> None:
    snapshot = evaluate_calendar(
        [_event()],
        as_of=_utc(2026, 9, 13, 12, 0),  # 72h old > 48h default
        now=_utc(2026, 9, 16, 12, 0),
    )
    assert snapshot.calendar_stale is True
    assert snapshot.degraded_reason is not None and "stale" in snapshot.degraded_reason
    assert len(snapshot.windows) == 1  # Risk node still gates on last-known windows


def test_evaluate_at_max_age_boundary_is_fresh() -> None:
    snapshot = evaluate_calendar(
        [],
        as_of=_utc(2026, 9, 14, 12, 0),  # exactly 48h old
        now=_utc(2026, 9, 16, 12, 0),
    )
    assert snapshot.calendar_stale is False


def test_naive_datetimes_assumed_utc() -> None:
    naive_event = HighImpactEvent(
        title="CPI m/m",
        country="USD",
        start_utc=datetime(2026, 9, 16, 12, 30),  # naive → UTC
        impact="High",
        forecast="",
        previous="",
        is_gold_critical=True,
    )
    (window,) = events_to_blocked_windows([naive_event])
    assert window.start == _utc(2026, 9, 16, 12, 0)


def test_windows_config_defaults_match_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CALENDAR_BLOCK_MINUTES_BEFORE", raising=False)
    monkeypatch.delenv("CALENDAR_BLOCK_MINUTES_AFTER", raising=False)
    config = WindowsConfig.from_env()
    assert (config.block_minutes_before, config.block_minutes_after) == (30, 30)


def test_windows_config_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CALENDAR_BLOCK_MINUTES_BEFORE", "15")
    monkeypatch.setenv("CALENDAR_BLOCK_MINUTES_AFTER", "45")
    config = WindowsConfig.from_env()
    assert (config.block_minutes_before, config.block_minutes_after) == (15, 45)
