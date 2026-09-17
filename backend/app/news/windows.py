"""Calendar events → session-filter blocked windows (plan §6.1).

Pure module: converts :class:`HighImpactEvent` lists to the blocked-window
list shape the Phase 3 ``risk/session.py`` seam already accepts
(:class:`BlockedWindow`, consumed via ``entry_allowed``). No Phase 3 signature
changes — Phase 4 is the first real producer for that seam.

Failure semantics (fail-closed): :func:`evaluate_calendar` always returns a
:class:`CalendarSnapshot`. A missing fetch (``as_of=None``) or a cache older
than ``max_age_hours`` sets ``calendar_stale=True`` with a named
``degraded_reason``; stale snapshots still carry the last-known windows so the
Risk node gates on them, and the run record flags ``calendarStale``.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from app.news.calendar import HighImpactEvent
from app.risk.session import BlockedWindow
from app.timeutil import as_utc

if TYPE_CHECKING:
    from app.settings import Settings


def _env_int(name: str, default: int) -> int:
    """Strict int parsing: ``"30.9"`` is rejected (no silent truncation)."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class WindowsConfig:
    """Per-module window config holding the plan §11 defaults (±30 min)."""

    block_minutes_before: int = 30
    block_minutes_after: int = 30

    @classmethod
    def from_env(cls) -> WindowsConfig:
        """Build config from the environment, falling back to plan defaults."""
        return cls(
            block_minutes_before=_env_int("CALENDAR_BLOCK_MINUTES_BEFORE", 30),
            block_minutes_after=_env_int("CALENDAR_BLOCK_MINUTES_AFTER", 30),
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> WindowsConfig:
        """Build from ``Settings`` (single source of truth, I4)."""
        return cls(
            block_minutes_before=settings.calendar_block_minutes_before,
            block_minutes_after=settings.calendar_block_minutes_after,
        )


@dataclass(frozen=True, slots=True)
class CalendarSnapshot:
    """Window-builder output: windows plus the fail-closed staleness path."""

    windows: tuple[BlockedWindow, ...]
    calendar_stale: bool
    degraded_reason: str | None
    as_of: datetime | None
    event_count: int


def _as_utc(ts: datetime) -> datetime:
    """Local alias over :func:`app.timeutil.as_utc` (single UTC policy)."""
    return as_utc(ts)


def events_to_blocked_windows(
    events: Sequence[HighImpactEvent],
    *,
    before_minutes: int = 30,
    after_minutes: int = 30,
) -> tuple[BlockedWindow, ...]:
    """Convert events to ``BlockedWindow`` tuples (inclusive bounds, UTC)."""
    windows: list[BlockedWindow] = []
    for event in events:
        start = _as_utc(event.start_utc)
        windows.append(
            BlockedWindow(
                start=start - timedelta(minutes=before_minutes),
                end=start + timedelta(minutes=after_minutes),
                reason=f"High-impact news: {event.title} [{event.country}]",
            )
        )
    return tuple(windows)


def evaluate_calendar(
    events: Sequence[HighImpactEvent],
    *,
    as_of: datetime | None,
    now: datetime,
    max_age_hours: float = 48.0,
    before_minutes: int = 30,
    after_minutes: int = 30,
) -> CalendarSnapshot:
    """Build the snapshot the runner feeds to the session filter.

    ``as_of=None`` (never fetched / unreachable feed) is fail-closed stale with
    empty windows. A fetch older than ``max_age_hours`` is stale but still
    carries last-known windows. Fresh data — even with zero events — is not
    stale: empty headlines/windows never block.
    """
    now_utc = _as_utc(now)
    if as_of is None:
        return CalendarSnapshot(
            windows=(),
            calendar_stale=True,
            degraded_reason="calendar-unreachable: no successful fetch yet",
            as_of=None,
            event_count=len(events),
        )
    as_of_utc = _as_utc(as_of)
    age_hours = max(0.0, (now_utc - as_of_utc).total_seconds() / 3600.0)
    windows = events_to_blocked_windows(
        events, before_minutes=before_minutes, after_minutes=after_minutes
    )
    if age_hours > max_age_hours:
        return CalendarSnapshot(
            windows=windows,
            calendar_stale=True,
            degraded_reason=(
                f"calendar-stale: last fetch {age_hours:.1f}h ago exceeds {max_age_hours:g}h"
            ),
            as_of=as_of_utc,
            event_count=len(events),
        )
    return CalendarSnapshot(
        windows=windows,
        calendar_stale=False,
        degraded_reason=None,
        as_of=as_of_utc,
        event_count=len(events),
    )


__all__ = [
    "CalendarSnapshot",
    "WindowsConfig",
    "evaluate_calendar",
    "events_to_blocked_windows",
]
