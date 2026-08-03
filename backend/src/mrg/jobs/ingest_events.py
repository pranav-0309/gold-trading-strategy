"""Background job: event calendar ingestion (FMP + local JSON fallback).

Runs 1x/day at 01:30 UAE. Fetches next 30 days of events and stores in `events`.
Falls back to local `events.json` (and finally to an empty result with WARNING)
per docs/DATA_PIPELINE.md §5.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from mrg.audit import write as audit
from mrg.config import get_settings
from mrg.data import events as events_module
from mrg import db as db_module
from mrg.models import Event
from mrg.utils import uae_now
from mrg.utils.logging import get_logger

log = get_logger("mrg.jobs.ingest_events")

DEFAULT_FALLBACK_PATH = Path(__file__).resolve().parents[3] / "data" / "events.json"


def _store(db, ev) -> None:
    existing = (
        db.query(Event)
        .filter_by(date=ev.date.isoformat(), type=ev.type)
        .one_or_none()
    )
    if existing is not None:
        return
    db.add(
        Event(
            date=ev.date.isoformat(),
            time_uae=ev.time_uae,
            type=ev.type,
            name=ev.name,
            fetched_at=uae_now().isoformat(),
        )
    )
    db.commit()


async def run() -> None:
    s = get_settings()
    db = db_module.SessionLocal()
    start = date.today()
    end = start + timedelta(days=30)
    try:
        events = await events_module.fetch_calendar(
            api_key=s.fmp_api_key,
            start=start,
            end=end,
            fallback_path=DEFAULT_FALLBACK_PATH,
        )
        for ev in events:
            _store(db, ev)
        audit(
            db,
            component="INGEST",
            level="INFO",
            message="ingest_events_done",
            context={"count": len(events), "start": start.isoformat(), "end": end.isoformat()},
        )
        log.info("ingest_events_done", count=len(events))
    except Exception as exc:
        log.error("ingest_events_failed", error=str(exc))
        audit(
            db,
            component="INGEST",
            level="ERROR",
            message="ingest_events_failed",
            context={"error": str(exc)},
        )
    finally:
        db.close()
