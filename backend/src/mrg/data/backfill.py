"""One-time historical data ingestion for backtests.

Idempotent + resumable. Called manually OR auto-triggered by the backtest
driver when candles are missing for the requested range.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from mrg import db as db_module
from mrg.audit import write as audit
from mrg.data import fred_client, yfinance_client
from mrg.data.oanda_client import OandaClient
from mrg.models import Candle, DailyIndicator, Event
from mrg.utils import iso_utc, uae_now
from mrg.utils.logging import get_logger

log = get_logger("mrg.data.backfill")

CANDLE_CHUNK = 5_000
GLOBAL_FALLBACK_PATH = Path(__file__).resolve().parents[3] / "data" / "events.json"


class BackfillError(Exception):
    """Raised on irrecoverable gaps or repeated failures."""


def backfill(start_date: date, end_date: date) -> None:
    """Sync orchestrator: runs the async backfill under asyncio.run."""
    asyncio.run(_backfill_async(start_date, end_date))


async def _backfill_async(start: date, end: date) -> None:
    db = db_module.SessionLocal()
    try:
        last_ts = _latest_candle_ts(db)
        if last_ts is not None:
            effective_start = last_ts.date() - timedelta(days=1)
        else:
            effective_start = start
        if effective_start < start:
            effective_start = start

        log.info("backfill_start", start=start.isoformat(), end=end.isoformat())
        audit(db, component="INGEST", level="INFO", message="backfill_start",
              context={"start": start.isoformat(), "end": end.isoformat()})

        await _backfill_candles(db, effective_start, end)
        await _backfill_dxy_vix(db, start, end)
        await _backfill_tips(db, start, end)
        await _backfill_events(db, start, end)

        audit(db, component="INGEST", level="INFO", message="backfill_done")
        log.info("backfill_done")
    except BackfillError as exc:
        audit(db, component="INGEST", level="ERROR", message="backfill_failed",
              context={"error": str(exc)})
        raise
    finally:
        db.close()


def _latest_candle_ts(db) -> datetime | None:
    row = (
        db.query(Candle)
        .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
        .order_by(Candle.timestamp.desc())
        .first()
    )
    if row is None:
        return None
    ts_str = row.timestamp
    if ts_str.endswith("Z"):
        ts_str = ts_str[:-1] + "+00:00"
    return datetime.fromisoformat(ts_str)


async def _backfill_candles(db, start: date, end: date) -> None:
    from mrg.config import get_settings

    s = get_settings()
    if not s.oanda_api_key or not s.oanda_account_id:
        log.warning("backfill_skip_no_oanda_creds")
        return
    client = OandaClient(
        api_key=s.oanda_api_key, account_id=s.oanda_account_id, base_url=s.oanda_base_url
    )
    end_iso = f"{end.isoformat()}T00:00:00Z"
    written = 0
    while True:
        try:
            candles = await client.get_candles("XAU_USD", "H4", count=CANDLE_CHUNK, to=end_iso)
        except Exception as exc:
            log.warning("backfill_candles_fetch_failed", error=str(exc))
            raise BackfillError(f"OANDA fetch failed: {exc}")
        if not candles:
            break
        earliest = None
        for c in candles:
            ts = iso_utc(c.timestamp)
            if c.timestamp.date() < start:
                continue
            existing = (
                db.query(Candle)
                .filter_by(instrument="XAU_USD", granularity="H4", timestamp=ts)
                .one_or_none()
            )
            if existing is None:
                db.add(Candle(
                    instrument="XAU_USD", granularity="H4", timestamp=ts,
                    open=c.open, high=c.high, low=c.low, close=c.close, volume=c.volume,
                ))
                written += 1
            if earliest is None or c.timestamp < earliest:
                earliest = c.timestamp
        db.commit()
        if earliest is None or earliest.date() <= start:
            break
        end_iso = (earliest - timedelta(hours=4)).isoformat() + "Z"
        if len(candles) < CANDLE_CHUNK:
            break
    log.info("backfill_candles_done", written=written)
    audit(db, component="INGEST", level="INFO", message="backfill_candles_done",
          context={"written": written})


async def _backfill_dxy_vix(db, start: date, end: date) -> None:
    try:
        dxy = await yfinance_client.fetch_dxy_daily_for_range(start, end)
    except Exception as exc:
        log.warning("backfill_dxy_failed", error=str(exc))
        dxy = None
    if dxy is not None:
        for d, v in dxy.rows:
            _upsert_daily(db, "DXY", d, v, source="yfinance")
    try:
        vix = await yfinance_client.fetch_vix_daily_for_range(start, end)
    except Exception as exc:
        log.warning("backfill_vix_failed", error=str(exc))
        vix = None
    if vix is not None:
        for d, v in vix.rows:
            _upsert_daily(db, "VIX", d, v, source="yfinance")
    log.info("backfill_dxy_vix_done")


async def _backfill_tips(db, start: date, end: date) -> None:
    from mrg.config import get_settings

    s = get_settings()
    if not s.fred_api_key:
        log.warning("backfill_tips_skip_no_fred_key")
        return
    try:
        obs = await fred_client.fetch_series(s.fred_api_key, "DFII10", start=start, end=end)
    except Exception as exc:
        log.warning("backfill_tips_failed", error=str(exc))
        return
    for o in obs:
        _upsert_daily(db, "TIPS10Y", o.date, o.value, source="fred")
    log.info("backfill_tips_done", count=len(obs))


async def _backfill_events(db, start: date, end: date) -> None:
    fallback = GLOBAL_FALLBACK_PATH
    if not fallback.exists():
        log.warning("backfill_events_no_fallback_json")
        return
    try:
        payload = json.loads(fallback.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("backfill_events_read_failed", error=str(exc))
        return
    for key, rows in payload.items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            try:
                d = date.fromisoformat(row["date"])
            except (KeyError, ValueError):
                continue
            if not (start <= d <= end):
                continue
            if key.startswith("fomc"):
                ttype = "FOMC"
            elif key == "overrides" and "type" in row:
                ttype = row["type"]
            else:
                continue
            time_uae = row.get("time_uae")
            if not time_uae:
                continue
            existing = (
                db.query(Event)
                .filter_by(date=d.isoformat(), type=ttype)
                .one_or_none()
            )
            if existing is not None:
                continue
            db.add(Event(
                date=d.isoformat(),
                time_uae=time_uae,
                type=ttype,
                name=str(row.get("name", ttype)),
                fetched_at=uae_now().isoformat(),
            ))
        db.commit()
    log.info("backfill_events_done")


def _upsert_daily(db, indicator: str, d: date, value: float, source: str) -> None:
    import json as _json

    existing = db.query(DailyIndicator).filter_by(indicator=indicator, date=d.isoformat()).one_or_none()
    extra = _json.dumps({"source": source})
    if existing is None:
        db.add(DailyIndicator(indicator=indicator, date=d.isoformat(), value=value, extra_json=extra))
    else:
        existing.value = value
        existing.extra_json = extra
    db.commit()
