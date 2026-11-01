"""Session/rollover/weekend/news-window entry filter (plan §5.4).

Rules:

* Daily rollover (17:00–18:00 New York = 21:00–22:00 GMT in US summer,
  22:00–23:00 GMT in US winter) hard-blocked, boundaries inclusive,
  non-configurable in v1.
* Weekend (GMT): no new entries after Friday 20:00 GMT until Sunday 22:05 GMT
  (the broker's last Friday M15 bar is 20:45 UTC; closed by 21:00).
* Weekend flatten is a first-class signal: :func:`should_flatten` reports
  whether ``weekendFlatTimeGMT`` (default ``"20:30"`` Friday) has passed.
* News seam: an explicit blocked-window list (start/end UTC + reason) that
  defaults to empty; Phase 4 will feed it from the calendar.

Pure module: stdlib only. Naive datetimes are assumed UTC.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from zoneinfo import ZoneInfo

#: The FX daily rollover/swap window follows New York: 17:00–18:00 there is
#: 21:00–22:00 GMT in US summer and 22:00–23:00 GMT in US winter. Anchoring to
#: the zone (not a GMT constant) keeps it on the broker's 00:00–01:00 server
#: break, which moves by an hour at the same US DST switch.
_ROLLOVER_TZ = ZoneInfo("America/New_York")
ROLLOVER_START_MIN = 17 * 60
ROLLOVER_END_MIN = 18 * 60

TradingSession = Literal["asian", "london", "newyork", "rollover"]


@dataclass(frozen=True, slots=True)
class BlockedWindow:
    """One explicit no-trade window (the Phase 4 news seam)."""

    start: datetime
    end: datetime
    reason: str


def _as_utc(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC)


def _parse_hhmm(value: str) -> int:
    hh, mm = value.split(":")
    return int(hh) * 60 + int(mm)


def is_rollover(ts: datetime) -> bool:
    """True inside 17:00:00–18:00:00 New York (21:00–22:00 GMT in US summer)."""
    t = _as_utc(ts).astimezone(_ROLLOVER_TZ)
    secs = t.hour * 3600 + t.minute * 60 + t.second
    return ROLLOVER_START_MIN * 60 <= secs <= ROLLOVER_END_MIN * 60


def session_for_timestamp(epoch_ms: int) -> TradingSession:
    """Map a UTC timestamp to the contract ``TradingSession`` (GMT estimate).

    The ``rollover`` label stays on the fixed 21:00–22:00 GMT window so stored
    labels stay comparable (the real window is 22:00–23:00 GMT in US winter;
    :func:`is_rollover` is the DST-aware gate). Overnight 22:00–08:00 counts as
    Asian. Boundaries are estimates for trade labelling, not gate logic.
    """
    moment = datetime.fromtimestamp(epoch_ms / 1000, tz=UTC)
    mins = moment.hour * 60 + moment.minute
    if 21 * 60 <= mins < 22 * 60:
        return "rollover"
    if mins >= 22 * 60 or mins < 8 * 60:
        return "asian"
    if mins < 13 * 60:
        return "london"
    return "newyork"


def is_weekend_closed(
    ts: datetime,
    *,
    friday_cutoff: str = "20:00",
    sunday_reopen: str = "22:05",
) -> bool:
    """True when weekend rules forbid new entries at ``ts``."""
    t = _as_utc(ts)
    mins = t.hour * 60 + t.minute + t.second / 60.0
    weekday = t.weekday()  # Monday=0 … Sunday=6
    if weekday == 5:
        return True
    if weekday == 4 and mins >= _parse_hhmm(friday_cutoff):
        return True
    return weekday == 6 and mins < _parse_hhmm(sunday_reopen)


def entry_allowed(
    ts: datetime,
    blocked_windows: tuple[BlockedWindow, ...] | list[BlockedWindow] = (),
    *,
    friday_cutoff: str = "20:00",
    sunday_reopen: str = "22:05",
) -> tuple[bool, str | None]:
    """Return ``(allowed, reason)``; ``reason`` is None when allowed."""
    t = _as_utc(ts)
    if is_rollover(t):
        return False, "rollover 17:00-18:00 New York"
    if is_weekend_closed(t, friday_cutoff=friday_cutoff, sunday_reopen=sunday_reopen):
        return False, "weekend close"
    for w in blocked_windows:
        if w.start <= t <= w.end:
            return False, w.reason
    return True, None


def should_flatten(ts: datetime, *, flat_time: str = "20:30") -> bool:
    """True once the Friday weekend-flatten time has passed (configurable)."""
    t = _as_utc(ts)
    if t.weekday() != 4:
        return False
    mins = t.hour * 60 + t.minute + t.second / 60.0
    return mins >= _parse_hhmm(flat_time)


__all__ = [
    "BlockedWindow",
    "TradingSession",
    "entry_allowed",
    "is_rollover",
    "is_weekend_closed",
    "session_for_timestamp",
    "should_flatten",
]
