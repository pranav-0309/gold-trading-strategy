"""Background job: daily indicator ingestion (DXY, TIPS10Y, VIX).

Runs 1x/day at 01:00 UAE. Fetches the previous day's data and stores it in
`daily_indicators`.

Per docs/DATA_PIPELINE.md §1 and §3-§5.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from mrg.audit import write as audit
from mrg.config import get_settings
from mrg.data import fred_client, yfinance_client
from mrg import db as db_module
from mrg.models import DailyIndicator
from mrg.utils.logging import get_logger

log = get_logger("mrg.jobs.ingest_daily")


def _store(db, indicator: str, d: date, value: float, extra: dict | None = None) -> None:
    existing = db.query(DailyIndicator).filter_by(indicator=indicator, date=d.isoformat()).one_or_none()
    payload = json.dumps(extra) if extra else None
    if existing is None:
        db.add(
            DailyIndicator(
                indicator=indicator,
                date=d.isoformat(),
                value=value,
                extra_json=payload,
            )
        )
    else:
        existing.value = value
        existing.extra_json = payload
    db.commit()


async def run() -> None:
    s = get_settings()
    db = db_module.SessionLocal()
    target = date.today() - timedelta(days=1)
    try:
        dxy = await yfinance_client.fetch_dxy(lookback_days=30)
        if dxy.rows:
            latest = dxy.rows[-1]
            _store(db, "DXY", latest[0], latest[1], extra={"source": "yfinance"})
            log.info("ingest_daily_dxy", date=latest[0].isoformat(), value=latest[1])
        else:
            log.warning("ingest_daily_dxy_empty")
            audit(db, component="INGEST", level="WARNING", message="ingest_daily_dxy_empty")

        vix = await yfinance_client.fetch_vix(lookback_days=30)
        if vix.rows:
            latest = vix.rows[-1]
            _store(db, "VIX", latest[0], latest[1], extra={"source": "yfinance"})
            log.info("ingest_daily_vix", date=latest[0].isoformat(), value=latest[1])
        else:
            log.warning("ingest_daily_vix_empty")
            audit(db, component="INGEST", level="WARNING", message="ingest_daily_vix_empty")

        if s.fred_api_key:
            try:
                obs = await fred_client.fetch_series(s.fred_api_key, "DFII10", start=date(2010, 1, 1), end=target)
                if obs:
                    o = obs[-1]
                    _store(
                        db,
                        "TIPS10Y",
                        o.date,
                        o.value,
                        extra={"source": "fred", "series_id": "DFII10"},
                    )
                    log.info("ingest_daily_tips", date=o.date.isoformat(), value=o.value)
                else:
                    log.warning("ingest_daily_tips_empty")
                    audit(db, component="INGEST", level="WARNING", message="ingest_daily_tips_empty")
            except Exception as exc:
                log.warning("ingest_daily_tips_failed", error=str(exc))
                audit(
                    db,
                    component="INGEST",
                    level="WARNING",
                    message="ingest_daily_tips_failed",
                    context={"error": str(exc)},
                )
        else:
            log.info("ingest_daily_tips_skipped_no_api_key")

        audit(db, component="INGEST", level="INFO", message="ingest_daily_done")
    except Exception as exc:
        log.error("ingest_daily_failed", error=str(exc))
        audit(db, component="INGEST", level="ERROR", message="ingest_daily_failed", context={"error": str(exc)})
    finally:
        db.close()
