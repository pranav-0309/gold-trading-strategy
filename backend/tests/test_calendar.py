"""Calendar parser/fetch tests (plan §12 Calendar row).

Fixture-based; no test touches the network (live fetch uses
``httpx.MockTransport``).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from app.news.calendar import (
    CalendarConfig,
    CalendarFetchError,
    CalendarParseError,
    calendar_age_hours,
    fetch_calendar_payload,
    parse_calendar_payload,
    should_refresh,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "ff_calendar_sample.json"


def _load_fixture() -> list[object]:
    return json.loads(FIXTURE_PATH.read_text())


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_parser_keeps_only_usd_high_impact() -> None:
    result = parse_calendar_payload(_load_fixture())
    titles = [event.title for event in result.events]
    assert titles == [
        "Non-Farm Employment Change",
        "Unemployment Rate",
        "CPI m/m",
        "FOMC Statement",
        "Unemployment Claims",
    ]
    assert all(event.country == "USD" for event in result.events)


def test_gold_critical_subset_matched() -> None:
    result = parse_calendar_payload(_load_fixture())
    critical = {event.title: event.is_gold_critical for event in result.events}
    assert critical["Non-Farm Employment Change"] is True
    assert critical["CPI m/m"] is True
    assert critical["FOMC Statement"] is True
    assert critical["Unemployment Rate"] is False
    assert critical["Unemployment Claims"] is False


def test_event_times_normalised_to_utc() -> None:
    result = parse_calendar_payload(_load_fixture())
    by_title = {event.title: event for event in result.events}
    # 08:30 at UTC-04:00 → 12:30 UTC; 14:00 at UTC-04:00 → 18:00 UTC.
    assert by_title["Non-Farm Employment Change"].start_utc == _utc(2026, 9, 4, 12, 30)
    assert by_title["FOMC Statement"].start_utc == _utc(2026, 9, 16, 18, 0)
    assert all(event.start_utc.tzinfo is not None for event in result.events)


def test_events_sorted_by_time() -> None:
    result = parse_calendar_payload(_load_fixture())
    starts = [event.start_utc for event in result.events]
    assert starts == sorted(starts)


def test_skipped_rows_counted() -> None:
    # USD Medium/Low (2) + CAD/GBP High (2) + missing date (1) + bad date (1)
    # + non-object row (1) = 7 skipped.
    result = parse_calendar_payload(_load_fixture())
    assert result.skipped == 7


def test_top_level_non_list_raises() -> None:
    with pytest.raises(CalendarParseError):
        parse_calendar_payload({"title": "not an array"})


def test_empty_list_parses_to_empty() -> None:
    result = parse_calendar_payload([])
    assert result.events == ()
    assert result.skipped == 0


async def test_fetch_success_returns_decoded_payload() -> None:
    payload = _load_fixture()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        fetched = await fetch_calendar_payload(client, "https://example.com/feed.json")
    assert fetched == payload


async def test_fetch_http_error_raises_named_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CalendarFetchError, match="calendar fetch failed"):
            await fetch_calendar_payload(client, "https://example.com/feed.json")


async def test_fetch_invalid_json_raises_named_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "application/json"}, text="not json{"
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CalendarFetchError, match="invalid JSON"):
            await fetch_calendar_payload(client, "https://example.com/feed.json")


async def test_fetch_non_json_content_type_raises_named_error() -> None:
    """S2: HTML/text bodies fail closed instead of reaching the JSON parser."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>not a feed</html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CalendarFetchError, match="non-JSON content-type"):
            await fetch_calendar_payload(client, "https://example.com/feed.json")


async def test_fetch_oversize_body_raises_named_error() -> None:
    """S2: bodies over CALENDAR_MAX_BYTES fail closed instead of filling memory."""
    from app.news.calendar import CALENDAR_MAX_BYTES

    def handler(request: httpx.Request) -> httpx.Response:
        big = "[" + "1," * (CALENDAR_MAX_BYTES // 2) + "]"
        return httpx.Response(200, headers={"content-type": "application/json"}, text=big)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CalendarFetchError, match="exceeded"):
            await fetch_calendar_payload(client, "https://example.com/feed.json")


async def test_fetch_transport_error_raises_named_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CalendarFetchError, match="calendar fetch failed"):
            await fetch_calendar_payload(client, "https://example.com/feed.json")


def test_should_refresh() -> None:
    now = _utc(2026, 9, 16, 12, 0)
    assert should_refresh(None, now) is True
    assert should_refresh(_utc(2026, 9, 16, 11, 0), now, refresh_hours=6.0) is False
    assert should_refresh(_utc(2026, 9, 16, 5, 59), now, refresh_hours=6.0) is True


def test_calendar_age_hours() -> None:
    now = _utc(2026, 9, 16, 12, 0)
    assert calendar_age_hours(None, now) is None
    assert calendar_age_hours(_utc(2026, 9, 16, 6, 0), now) == pytest.approx(6.0)


def test_config_defaults_match_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "CALENDAR_FEED_URL",
        "CALENDAR_REFRESH_HOURS",
        "CALENDAR_MAX_AGE_HOURS",
    ):
        monkeypatch.delenv(key, raising=False)
    config = CalendarConfig.from_env()
    assert config.feed_url.endswith("ff_calendar_thisweek.json")
    assert config.refresh_hours == 6.0
    assert config.max_age_hours == 48.0


def test_config_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CALENDAR_FEED_URL", "https://example.com/cal.json")
    monkeypatch.setenv("CALENDAR_REFRESH_HOURS", "1")
    monkeypatch.setenv("CALENDAR_MAX_AGE_HOURS", "12")
    config = CalendarConfig.from_env()
    assert config.feed_url == "https://example.com/cal.json"
    assert config.refresh_hours == 1.0
    assert config.max_age_hours == 12.0
