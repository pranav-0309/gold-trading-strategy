"""GET /api/health — liveness + component status.

Public (no auth) per docs/OPERATIONS.md §4.1.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from mrg import __version__
from mrg.config import get_settings
from mrg.db import get_db
from mrg.models import AuditLog, Candle, LiveOrder, PaperState, RegimeState, Signal, Trade
from mrg.schemas import HealthComponentStatus, HealthResponse
from mrg.settings import get_setting

router = APIRouter()


def _db_ok(db: Session) -> bool:
    try:
        db.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _last_candle_age_seconds(db: Session) -> int | None:
    row = (
        db.query(Candle)
        .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
        .order_by(Candle.timestamp.desc())
        .first()
    )
    if row is None:
        return None
    ts = row.timestamp
    # stored as ISO 8601 UTC
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    candle_dt = datetime.fromisoformat(ts)
    if candle_dt.tzinfo is None:
        candle_dt = candle_dt.replace(tzinfo=timezone.utc)
    age = (datetime.now(tz=timezone.utc) - candle_dt).total_seconds()
    return int(age)


def _last_audit_at(db: Session, message_prefix: str) -> str | None:
    row = (
        db.query(AuditLog)
        .filter(AuditLog.message.like(f"{message_prefix}%"))
        .order_by(AuditLog.timestamp.desc())
        .first()
    )
    return row.timestamp if row is not None else None


@router.get("/health", response_model=HealthResponse)
def health(
    db: Annotated[Session, Depends(get_db)],
) -> HealthResponse:
    settings = get_settings()
    db_ok = _db_ok(db)
    last_candle_age = _last_candle_age_seconds(db) if db_ok else None
    last_regime_at = _last_audit_at(db, "eval_regime_done") if db_ok else None
    last_signal_at = _last_audit_at(db, "eval_signal_done") if db_ok else None
    last_regime_row = (
        db.query(RegimeState).order_by(RegimeState.date.desc()).first()
        if db_ok
        else None
    )

    # NEW: last eval/signal/trade timestamps for the dashboard's activity feed.
    paper_state = db.query(PaperState).filter_by(id=1).first() if db_ok else None
    last_signal_row = (
        db.query(Signal).order_by(Signal.timestamp.desc()).first() if db_ok else None
    )
    last_trade_row = (
        db.query(Trade)
        .filter(Trade.run_id.is_(None))
        .order_by(Trade.closed_at.desc())
        .first()
        if db_ok
        else None
    )
    last_order_row = (
        db.query(LiveOrder).order_by(LiveOrder.created_at.desc()).first() if db_ok else None
    )

    last_reconcile_at = get_setting(db, "last_reconcile_at") if db_ok else None
    last_order_at = last_order_row.created_at if last_order_row else None
    kill_switch_state = get_setting(db, "kill_switch_state", default="OFF") or "OFF"
    live_poll_at = get_setting(db, "live_poll_at") if db_ok else None
    telegram_configured = bool(settings.telegram_bot_token)
    telegram_chat_id_configured = bool(get_setting(db, "telegram_chat_id"))
    alerts_enabled = settings.alerts_enabled
    last_alert_at = get_setting(db, "last_alert_at")
    last_alert_status = get_setting(db, "last_alert_status")

    components = HealthComponentStatus(
        database="ok" if db_ok else "error",
        oanda_api="unknown",  # Phase 0 doesn't poll OANDA continuously
        last_candle_age_seconds=last_candle_age,
        last_regime_eval_at=last_regime_at,
        last_signal_eval_at=last_signal_at,
        open_positions=0,  # Phase 0 has no live positions
    )

    # Overall status: ok if DB is reachable; degraded if a key table is empty.
    status = "ok" if db_ok else "error"
    if db_ok and last_candle_age is None and last_regime_row is None:
        status = "degraded"

    return HealthResponse(
        status=status,
        components=components,
        version=__version__,
        mode=settings.mode,
        last_eval_at=paper_state.last_eval_at if paper_state else None,
        last_signal_at=last_signal_row.timestamp if last_signal_row else None,
        last_trade_at=last_trade_row.closed_at if last_trade_row else None,
        last_reconcile_at=last_reconcile_at,
        last_order_at=last_order_at,
        kill_switch_state=kill_switch_state,
        live_poll_at=live_poll_at,
        telegram_configured=telegram_configured,
        telegram_chat_id_configured=telegram_chat_id_configured,
        alerts_enabled=alerts_enabled,
        last_alert_at=last_alert_at,
        last_alert_status=last_alert_status,
    )
