"""Session/rollover/weekend/news-window filter tests (plan §5.4, §12 rows)."""

from __future__ import annotations

from datetime import UTC, datetime

from app.risk.session import (
    BlockedWindow,
    entry_allowed,
    is_rollover,
    is_weekend_closed,
    session_for_timestamp,
    should_flatten,
)


def _utc(y: int, m: int, d: int, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=UTC)


# Known Fridays/Sundays: 2026-09-18 is a Friday, 2026-09-20 is a Sunday.
FRI = (2026, 9, 18)
SUN = (2026, 9, 20)
WED = (2026, 9, 16)


def test_rollover_boundaries_inclusive() -> None:
    assert is_rollover(_utc(*WED, 21, 0, 0)) is True
    assert is_rollover(_utc(*WED, 22, 0, 0)) is True
    assert is_rollover(_utc(*WED, 21, 30)) is True
    assert is_rollover(_utc(*WED, 20, 59, 59)) is False
    assert is_rollover(_utc(*WED, 22, 0, 1)) is False


def test_rollover_follows_us_dst() -> None:
    # After the US fall-back (2026-11-01) rollover is 22:00-23:00 GMT, not 21:00.
    winter = (2026, 11, 2)
    assert is_rollover(_utc(*winter, 22, 30)) is True
    assert is_rollover(_utc(*winter, 21, 30)) is False
    assert is_rollover(_utc(*winter, 20, 59, 59)) is False
    assert is_rollover(_utc(*winter, 23, 0, 1)) is False


def test_entry_blocked_during_rollover() -> None:
    allowed, reason = entry_allowed(_utc(*WED, 21, 30))
    assert allowed is False
    assert reason is not None


def test_friday_entry_cutoff() -> None:
    # The broker's last Friday M15 bar is 20:45 UTC; the new cutoff is 20:00
    # so no entry is left holding into the 21:00 close.
    allowed, _ = entry_allowed(_utc(*FRI, 19, 59, 59))
    assert allowed is True
    allowed, reason = entry_allowed(_utc(*FRI, 20, 0))
    assert allowed is False
    assert reason is not None
    allowed, reason = entry_allowed(_utc(*FRI, 21, 29, 59))
    assert allowed is False
    assert reason is not None
    allowed, reason = entry_allowed(_utc(*FRI, 22, 0, 1))
    assert allowed is False
    assert reason is not None


def test_weekend_closed_saturday_and_sunday_morning() -> None:
    assert is_weekend_closed(_utc(2026, 9, 19, 12, 0)) is True  # Saturday
    assert is_weekend_closed(_utc(*SUN, 22, 4, 59)) is True
    assert is_weekend_closed(_utc(*SUN, 22, 5)) is False  # reopen
    assert is_weekend_closed(_utc(*WED, 12, 0)) is False


def test_sunday_reopen_allows_entries() -> None:
    allowed, _ = entry_allowed(_utc(*SUN, 22, 5))
    assert allowed is True


def test_blocked_window_list_respected() -> None:
    windows = [
        BlockedWindow(
            start=_utc(*WED, 13, 30),
            end=_utc(*WED, 14, 0),
            reason="CPI",
        )
    ]
    allowed, reason = entry_allowed(_utc(*WED, 13, 45), blocked_windows=windows)
    assert allowed is False
    assert reason == "CPI"
    allowed, _ = entry_allowed(_utc(*WED, 15, 0), blocked_windows=windows)
    assert allowed is True


def test_empty_blocked_list_default() -> None:
    allowed, _ = entry_allowed(_utc(*WED, 15, 0))
    assert allowed is True


def test_should_flatten_friday_2030_default() -> None:
    assert should_flatten(_utc(*FRI, 20, 29, 59)) is False
    assert should_flatten(_utc(*FRI, 20, 30)) is True
    assert should_flatten(_utc(*FRI, 22, 30)) is True


def test_should_flatten_not_other_days() -> None:
    assert should_flatten(_utc(*WED, 21, 45)) is False
    assert should_flatten(_utc(*SUN, 21, 45)) is False


def test_should_flatten_configurable_time() -> None:
    assert should_flatten(_utc(*FRI, 21, 30), flat_time="21:30") is True
    assert should_flatten(_utc(*FRI, 21, 29), flat_time="21:30") is False


def _epoch_ms(y: int, m: int, d: int, hh: int, mm: int) -> int:
    return int(_utc(y, m, d, hh, mm).timestamp() * 1000)


def test_session_for_timestamp_boundaries() -> None:
    # Wednesday 2026-09-16: rollover 21:00-22:00, asian 22:00-08:00,
    # london 08:00-13:00, newyork from 13:00.
    assert session_for_timestamp(_epoch_ms(*WED, 21, 0)) == "rollover"
    assert session_for_timestamp(_epoch_ms(*WED, 23, 0)) == "asian"
    assert session_for_timestamp(_epoch_ms(*WED, 3, 0)) == "asian"
    assert session_for_timestamp(_epoch_ms(*WED, 9, 0)) == "london"
    assert session_for_timestamp(_epoch_ms(*WED, 15, 0)) == "newyork"
