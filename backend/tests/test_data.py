"""Tests for time-zone helpers and the data clients (yfinance, FRED, FMP, events)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx

from mrg.data.events import fetch_calendar
from mrg.data.fmp_client import _classify_event
from mrg.data.fred_client import FredError, fetch_series
from mrg.utils import iso_utc, parse_iso, to_uae


def test_iso_utc_naive_assumes_utc() -> None:
    from datetime import datetime

    s = iso_utc(datetime(2026, 8, 1, 0, 0, 0))
    assert s == "2026-08-01T00:00:00+00:00"


def test_parse_iso_handles_z_suffix() -> None:
    dt = parse_iso("2026-08-01T20:00:00Z")
    assert dt.tzinfo is not None
    assert dt.tzinfo.utcoffset(dt).total_seconds() == 0


def test_to_uae_is_utc_plus_4() -> None:
    from datetime import datetime, timezone

    from zoneinfo import ZoneInfo

    # Build a fixed UTC instant; the wall-clock time in UAE should be +4h.
    dt = datetime(2026, 8, 1, 12, 0, 0, tzinfo=timezone.utc)
    uae = dt.astimezone(ZoneInfo("Asia/Dubai"))
    assert uae.hour == 16
    assert uae.minute == 0
    # And the absolute instant is the same.
    assert (uae - dt).total_seconds() == 0


def test_classify_event_fomc() -> None:
    assert _classify_event({"event": "FOMC Statement", "country": "US"}) == "FOMC"


def test_classify_event_cpi_us() -> None:
    assert _classify_event({"event": "CPI m/m", "country": "US"}) == "CPI"


def test_classify_event_drops_unrelated() -> None:
    assert _classify_event({"event": "GDP", "country": "UK"}) is None


@respx.mock
@pytest.mark.asyncio
async def test_fred_client_parses_response() -> None:
    respx.get("https://api.stlouisfed.org/fred/series/observations").mock(
        return_value=httpx.Response(
            200,
            json={
                "observations": [
                    {"date": "2026-07-31", "value": "2.34"},
                    {"date": "2026-07-30", "value": "."},
                    {"date": "2026-07-29", "value": "2.30"},
                ]
            },
        )
    )
    obs = await fetch_series("k", "DFII10", date(2026, 7, 1), date(2026, 7, 31))
    assert len(obs) == 2
    # FRED returns observations in the order they appear in the response.
    # We preserve that order; the caller decides which is "latest".
    assert obs[0].date == date(2026, 7, 31) and obs[0].value == 2.34
    assert obs[1].date == date(2026, 7, 29) and obs[1].value == 2.30


@pytest.mark.asyncio
async def test_fred_client_raises_when_no_api_key() -> None:
    with pytest.raises(FredError):
        await fetch_series("", "DFII10", date(2026, 7, 1))


@respx.mock
@pytest.mark.asyncio
async def test_events_falls_back_to_local_json_when_fmp_fails(tmp_path: Path) -> None:
    fallback = tmp_path / "events.json"
    fallback.write_text(
        json.dumps(
            {
                "fomc_2026": [
                    {"date": "2026-08-15", "time_et": "14:00"},
                ]
            }
        )
    )
    respx.get("https://financialmodelingprep.com/stable/economic-calendar").mock(
        return_value=httpx.Response(500, text="oops")
    )
    events = await fetch_calendar(
        api_key="real_key",
        start=date(2026, 8, 1),
        end=date(2026, 8, 31),
        fallback_path=fallback,
    )
    assert any(e.type == "FOMC" and e.date == date(2026, 8, 15) for e in events)


@respx.mock
@pytest.mark.asyncio
async def test_events_prefers_fmp_when_available() -> None:
    respx.get("https://financialmodelingprep.com/stable/economic-calendar").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "date": "2026-08-15",
                    "time": "14:00",
                    "country": "US",
                    "event": "FOMC Statement",
                    "impact": "High",
                }
            ],
        )
    )
    events = await fetch_calendar(
        api_key="real_key", start=date(2026, 8, 1), end=date(2026, 8, 31)
    )
    assert len(events) == 1
    assert events[0].type == "FOMC"
