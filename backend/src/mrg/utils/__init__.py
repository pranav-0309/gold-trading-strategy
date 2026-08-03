"""Time zone helpers. UAE (Asia/Dubai, UTC+4) is the canonical internal zone.

OANDA returns UTC; yfinance returns exchange-local; FRED is US/Eastern; FMP is
event-local. Convert at the boundary using zoneinfo (DST-safe).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

UAE = ZoneInfo("Asia/Dubai")
UTC = timezone.utc
US_EASTERN = ZoneInfo("US/Eastern")


def now_utc() -> datetime:
    return datetime.now(UTC)


def to_uae(dt: datetime) -> datetime:
    return dt.astimezone(UAE)


def to_utc(dt: datetime) -> datetime:
    return dt.astimezone(UTC)


def uae_today() -> date:
    return datetime.now(UAE).date()


def uae_now() -> datetime:
    return datetime.now(UAE)


def iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


def parse_iso(s: str) -> datetime:
    """Parse an ISO 8601 timestamp. Accepts trailing 'Z' for UTC."""
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s)
