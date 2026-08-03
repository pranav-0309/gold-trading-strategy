"""Event calendar fetcher with fallback chain.

Per docs/DATA_PIPELINE.md §5:
1. FMP API (primary)
2. Local events.json (manually maintained, checked in to the repo)
3. Pattern-based generation (FOMC dates in events.json; NFP/CPI/PCE heuristic)
4. Empty result with WARNING (degraded mode — strategy operates without event filter)

Phase 0 ships (1) and (4). (2) and (3) are placeholders: we read events.json
if present and return its events when FMP is unavailable. Pattern-based
generation is a v1.1 candidate.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from mrg.data.fmp_client import FmpEvent, fetch_events as fmp_fetch
from mrg.utils.logging import get_logger

log = get_logger("mrg.data.events")


@dataclass(frozen=True)
class CalendarEvent:
    date: date
    time_uae: str
    type: str
    name: str


def _normalize_fmp(ev: FmpEvent) -> CalendarEvent:
    return CalendarEvent(date=ev.date, time_uae=ev.time_uae, type=ev.type, name=ev.name)


def _from_local_json(path: Path, start: date, end: date) -> list[CalendarEvent]:
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("events_json_read_failed", path=str(path), error=str(exc))
        return []
    events: list[CalendarEvent] = []
    for key, value in payload.items():
        if not isinstance(value, list):
            continue
        for row in value:
            try:
                d = date.fromisoformat(row["date"])
            except (KeyError, ValueError):
                continue
            if not (start <= d <= end):
                continue
            if key.startswith("fomc_") or key == "fomc":
                ttype = "FOMC"
            elif key == "overrides" and "type" in row:
                ttype = row["type"]
            else:
                continue
            time_et = row.get("time_et")
            time_uae = row.get("time_uae")
            if not time_uae and time_et:
                from zoneinfo import ZoneInfo
                from datetime import datetime
                from mrg.utils import UAE

                parsed = datetime.strptime(time_et, "%H:%M").time()
                today = datetime.now(ZoneInfo("US/Eastern")).date()
                local_dt = datetime.combine(d, parsed).replace(tzinfo=ZoneInfo("US/Eastern"))
                time_uae = local_dt.astimezone(UAE).strftime("%H:%M")
            if not time_uae:
                continue
            events.append(
                CalendarEvent(
                    date=d,
                    time_uae=time_uae,
                    type=ttype,
                    name=str(row.get("name", ttype)),
                )
            )
    return events


async def fetch_calendar(
    api_key: str,
    start: date,
    end: date,
    fallback_path: Path | None = None,
) -> list[CalendarEvent]:
    """Try FMP, then local events.json, then return [] (degraded mode)."""
    try:
        raw = await fmp_fetch(api_key, start, end)
        if raw:
            log.info("events_from_fmp", count=len(raw))
            return [_normalize_fmp(e) for e in raw]
    except Exception as exc:  # FmpError or transport
        log.warning("fmp_fetch_failed_falling_back", error=str(exc))

    if fallback_path is not None:
        local = _from_local_json(fallback_path, start, end)
        if local:
            log.info("events_from_local_json", count=len(local))
            return local

    log.warning("events_all_sources_failed_degraded_mode")
    return []
