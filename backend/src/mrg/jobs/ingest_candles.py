"""Background job: 4H XAU/USD candle ingestion.

Runs 6x/day at 04:05, 08:05, 12:05, 16:05, 20:05, 00:05 UAE.
Fetches the latest closed 4H candle from OANDA and stores it in `candles`.

Per docs/DATA_PIPELINE.md §2, candle requests always include
alignmentTimezone=UTC, dailyAlignment=0, smooth=false so boundaries are
UTC-aligned and DST-stable.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from mrg.audit import write as audit
from mrg.config import get_settings
from mrg.data.oanda_client import OandaClient
from mrg import db as db_module
from mrg.models import Candle
from mrg.utils import iso_utc
from mrg.utils.logging import get_logger

log = get_logger("mrg.jobs.ingest_candles")

INSTRUMENT = "XAU_USD"
GRANULARITY = "H4"


def _make_client() -> OandaClient:
    s = get_settings()
    if not s.oanda_api_key or not s.oanda_account_id:
        raise RuntimeError("OANDA credentials are not configured")
    return OandaClient(api_key=s.oanda_api_key, account_id=s.oanda_account_id, base_url=s.oanda_base_url)


def _store_candle(db: Session, ts: str, c) -> None:
    existing = (
        db.query(Candle)
        .filter_by(instrument=INSTRUMENT, granularity=GRANULARITY, timestamp=ts)
        .one_or_none()
    )
    if existing is not None:
        return
    row = Candle(
        instrument=INSTRUMENT,
        granularity=GRANULARITY,
        timestamp=ts,
        open=c.open,
        high=c.high,
        low=c.low,
        close=c.close,
        volume=c.volume,
    )
    db.add(row)
    db.commit()


async def run(count: int = 5) -> Optional[datetime]:
    """Fetch the last `count` 4H candles (default 5 covers the most recent close
    plus a small buffer for any 4H boundary skew).

    Returns the timestamp of the newest candle written, or None on failure.
    """
    db = db_module.SessionLocal()
    try:
        client = _make_client()
        candles = await client.get_candles(INSTRUMENT, GRANULARITY, count=count)
        if not candles:
            log.warning("ingest_candles_empty_response")
            audit(db, component="INGEST", level="WARNING", message="ingest_candles_empty_response")
            return None
        newest: Optional[datetime] = None
        for c in candles:
            ts = iso_utc(c.timestamp)
            _store_candle(db, ts, c)
            if newest is None or c.timestamp > newest:
                newest = c.timestamp
        audit(
            db,
            component="INGEST",
            level="INFO",
            message="ingest_candles_done",
            context={"count": len(candles), "newest": iso_utc(newest) if newest else None},
        )
        return newest
    except Exception as exc:
        log.error("ingest_candles_failed", error=str(exc))
        audit(db, component="INGEST", level="ERROR", message="ingest_candles_failed", context={"error": str(exc)})
        return None
    finally:
        db.close()
