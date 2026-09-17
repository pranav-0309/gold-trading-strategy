"""Faireconomy weekly calendar fetch + pure parse (plan §6.1).

The weekly JSON feed is the single calendar source: no API key, no signup.
Network IO lives only in :func:`fetch_calendar_payload`; parsing
(:func:`parse_calendar_payload`) is pure and fixture-tested, so a feed format
change shows up as a test failure, not a silent behaviour change.

Feed (verified live 2026-09-16): ``ff_calendar_thisweek.json`` returns a JSON
array of ``{"title", "country", "date", "impact", "forecast", "previous"}``
objects. ``date`` carries a numeric UTC offset (e.g.
``"2026-09-16T14:00:00-04:00"``); all parsed times are normalised to UTC.
``impact`` is one of ``High``/``Medium``/``Low``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from app.news.keywords import is_gold_critical, is_usd_high_impact

if TYPE_CHECKING:
    from app.settings import Settings

DEFAULT_CALENDAR_FEED_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"

#: S2: cap the calendar body held in memory (operator-configured mirrors are
#: trusted, but an oversized feed must fail closed, never OOM the worker).
CALENDAR_MAX_BYTES = 2_000_000


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class CalendarConfig:
    """Per-module calendar config holding the plan §11 defaults.

    Reads env overrides via :meth:`from_env`. A later wiring agent will move
    these fields into ``Settings`` (see deferred-wiring list in the wave
    summary); until then every consumer builds config here.
    """

    feed_url: str = DEFAULT_CALENDAR_FEED_URL
    refresh_hours: float = 6.0
    max_age_hours: float = 48.0

    @classmethod
    def from_env(cls) -> CalendarConfig:
        """Build config from the environment, falling back to plan defaults."""
        return cls(
            feed_url=os.environ.get("CALENDAR_FEED_URL", DEFAULT_CALENDAR_FEED_URL),
            refresh_hours=_env_float("CALENDAR_REFRESH_HOURS", 6.0),
            max_age_hours=_env_float("CALENDAR_MAX_AGE_HOURS", 48.0),
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> CalendarConfig:
        """Build from ``Settings`` (single source of truth, I4)."""
        return cls(
            feed_url=settings.calendar_feed_url,
            refresh_hours=settings.calendar_refresh_hours,
            max_age_hours=settings.calendar_max_age_hours,
        )


@dataclass(frozen=True, slots=True)
class HighImpactEvent:
    """One kept USD high-impact calendar event, UTC-normalised."""

    title: str
    country: str
    start_utc: datetime
    impact: str
    forecast: str
    previous: str
    is_gold_critical: bool


@dataclass(frozen=True, slots=True)
class ParseResult:
    """Parser output: kept events (time-sorted) plus the skipped-row count."""

    events: tuple[HighImpactEvent, ...]
    skipped: int


class CalendarFetchError(Exception):
    """Named failure: feed unreachable, non-2xx, or non-JSON payload."""


class CalendarParseError(Exception):
    """Named failure: top-level payload is not a JSON array."""


def _parse_event_time(raw: Any) -> datetime | None:
    """Parse a feed ``date`` value to UTC; None when missing/unparseable."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _parse_row(row: Any) -> HighImpactEvent | None:
    """Parse one feed object; None means skip (filtered out or malformed)."""
    if not isinstance(row, dict):
        return None
    title = row.get("title")
    if not isinstance(title, str) or not title.strip():
        return None
    country = row.get("country", "")
    impact = row.get("impact", "")
    if not isinstance(country, str) or not isinstance(impact, str):
        return None
    if not is_usd_high_impact(country, impact):
        return None
    start_utc = _parse_event_time(row.get("date"))
    if start_utc is None:
        return None
    forecast = row.get("forecast", "")
    previous = row.get("previous", "")
    return HighImpactEvent(
        title=title.strip(),
        country=country.strip().upper(),
        start_utc=start_utc,
        impact=impact.strip(),
        forecast=forecast if isinstance(forecast, str) else str(forecast),
        previous=previous if isinstance(previous, str) else str(previous),
        is_gold_critical=is_gold_critical(title),
    )


def parse_calendar_payload(payload: object) -> ParseResult:
    """Parse a decoded feed payload to kept events (pure, never raises on rows).

    Malformed or non-USD-high rows are counted in ``skipped``, never raised.
    Only a non-array top level raises :class:`CalendarParseError`.
    """
    if not isinstance(payload, list):
        raise CalendarParseError(f"expected a JSON array, got {type(payload).__name__}")
    events: list[HighImpactEvent] = []
    skipped = 0
    for row in payload:
        event = _parse_row(row)
        if event is None:
            skipped += 1
        else:
            events.append(event)
    events.sort(key=lambda event: event.start_utc)
    return ParseResult(events=tuple(events), skipped=skipped)


async def fetch_calendar_payload(
    client: httpx.AsyncClient, url: str, *, timeout_s: float = 20.0
) -> object:
    """Fetch and JSON-decode the feed; failures raise :class:`CalendarFetchError`.

    S2: the URL is an operator-owned knob (mirror allowlisting is a Phase 6
    UI concern), but the body is capped at ``CALENDAR_MAX_BYTES`` and must
    carry a JSON content type — anything else fails closed.
    """
    try:
        response = await client.get(url, timeout=timeout_s)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise CalendarFetchError(f"calendar fetch failed for {url}: {exc}") from exc
    content_type = response.headers.get("content-type", "")
    if "json" not in content_type.lower():
        raise CalendarFetchError(
            f"calendar fetch returned non-JSON content-type {content_type!r} from {url}"
        )
    if len(response.content) > CALENDAR_MAX_BYTES:
        raise CalendarFetchError(
            f"calendar fetch exceeded {CALENDAR_MAX_BYTES} bytes from {url}"
        )
    try:
        return response.json()
    except ValueError as exc:
        raise CalendarFetchError(f"calendar fetch returned invalid JSON from {url}: {exc}") from exc


def should_refresh(
    last_fetch: datetime | None, now: datetime, *, refresh_hours: float = 6.0
) -> bool:
    """True when no fetch happened yet or the last fetch is older than the window."""
    if last_fetch is None:
        return True
    age_s = (now - last_fetch).total_seconds()
    return age_s >= refresh_hours * 3600.0


def calendar_age_hours(last_fetch: datetime | None, now: datetime) -> float | None:
    """Age of the last good fetch in hours; None when never fetched."""
    if last_fetch is None:
        return None
    return max(0.0, (now - last_fetch).total_seconds() / 3600.0)


__all__ = [
    "CALENDAR_MAX_BYTES",
    "CalendarConfig",
    "CalendarFetchError",
    "CalendarParseError",
    "DEFAULT_CALENDAR_FEED_URL",
    "HighImpactEvent",
    "ParseResult",
    "calendar_age_hours",
    "fetch_calendar_payload",
    "parse_calendar_payload",
    "should_refresh",
]
