"""GET /api/overview — dashboard home.

Returns the current regime, last 4H candle, system health snapshot, plus
P&L (today/week/month), open positions, recent signals, and a system_health
sub-object. Preserves the legacy {regime, last_close, system, mode, version}
shape consumed by the frontend's page.tsx.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from mrg import __version__
from mrg.api.health import _last_audit_at, _last_candle_age_seconds
from mrg.auth import require_auth
from mrg.config import get_settings
from mrg.db import get_db
from mrg.models import Candle, PaperState, Position, RegimeState, Signal, Trade
from mrg.schemas import HealthComponentStatus, OverviewResponse
from mrg.settings import get_setting


router = APIRouter()


def _open_positions(db: Session, last_close: Optional[float]) -> list[dict]:
    open_positions_orm = db.query(Position).filter(Position.closed_at.is_(None)).all()
    result = []
    for p in open_positions_orm:
        if last_close is not None:
            if p.side == "LONG":
                unrealized = (last_close - p.entry_price) * p.remaining_units
            else:
                unrealized = (p.entry_price - last_close) * p.remaining_units
        else:
            unrealized = 0.0
        result.append({
            "id": p.id,
            "side": p.side,
            "remaining_units": p.remaining_units,
            "entry_price": p.entry_price,
            "current_stop": p.current_stop,
            "unrealized_pnl": unrealized,
        })
    return result


def _pnl_since(db: Session, start_iso: str) -> float:
    trades = db.query(Trade).filter(
        Trade.run_id.is_(None),
        Trade.closed_at >= start_iso,
    ).all()
    return sum(t.pnl for t in trades)


@router.get("/overview", response_model=OverviewResponse)
def overview(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> OverviewResponse:
    settings = get_settings()

    # Regime (preserved from existing handler)
    regime_row = db.query(RegimeState).order_by(RegimeState.date.desc()).first()
    regime_payload = None
    if regime_row is not None:
        regime_payload = {
            "date": regime_row.date,
            "state": regime_row.state,
            "persistent_days": regime_row.persistent_days,
            "tips_value": regime_row.tips_value,
            "tips_20d_change": regime_row.tips_20d_change,
            "dxy_value": regime_row.dxy_value,
            "dxy_sma": regime_row.dxy_sma,
            "vix_value": regime_row.vix_value,
            "vix_5d_change": regime_row.vix_5d_change,
            "tips_bullish": bool(regime_row.tips_bullish),
            "dxy_bullish": bool(regime_row.dxy_bullish),
            "vix_bullish": bool(regime_row.vix_bullish),
        }

    # Last close (preserved)
    candle = (
        db.query(Candle)
        .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
        .order_by(Candle.timestamp.desc())
        .first()
    )
    last_close_payload = None
    last_close_value: Optional[float] = None
    if candle is not None:
        last_close_payload = {
            "instrument": candle.instrument,
            "granularity": candle.granularity,
            "timestamp": candle.timestamp,
            "open": candle.open,
            "high": candle.high,
            "low": candle.low,
            "close": candle.close,
            "volume": candle.volume,
        }
        last_close_value = candle.close

    # Existing system health (preserved)
    system = HealthComponentStatus(
        database="ok",
        oanda_api="unknown",
        last_candle_age_seconds=_last_candle_age_seconds(db),
        last_regime_eval_at=_last_audit_at(db, "eval_regime_done"),
        last_signal_eval_at=_last_audit_at(db, "eval_signal_done"),
        open_positions=db.query(Position).filter(Position.closed_at.is_(None)).count(),
    ).model_dump()

    # NEW fields
    now = datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    week_start = (now - timedelta(days=7)).isoformat()
    month_start = (now - timedelta(days=30)).isoformat()

    recent_signals_rows = (
        db.query(Signal).order_by(Signal.timestamp.desc()).limit(10).all()
    )
    recent_signals = [
        {
            "id": s.id,
            "timestamp": s.timestamp,
            "type": s.type,
            "side": s.side,
            "fired": bool(s.fired),
            "reason": s.reason,
        }
        for s in recent_signals_rows
    ]

    paper_state = db.query(PaperState).filter_by(id=1).first()
    system_health = {
        "last_eval_at": paper_state.last_eval_at if paper_state else None,
        "mode": settings.mode,
    }

    alerts_health = {
        "enabled": settings.alerts_enabled,
        "configured": bool(get_setting(db, "telegram_chat_id")),
        "last_alert_at": get_setting(db, "last_alert_at"),
        "last_alert_event_type": get_setting(db, "last_alert_event_type"),
        "last_alert_status": get_setting(db, "last_alert_status"),
    }

    return OverviewResponse(
        regime=regime_payload,
        last_close=last_close_payload,
        system=system,
        pnl_today=_pnl_since(db, today_start),
        pnl_week=_pnl_since(db, week_start),
        pnl_month=_pnl_since(db, month_start),
        open_positions=_open_positions(db, last_close_value),
        recent_signals=recent_signals,
        system_health=system_health,
        mode=settings.mode,
        version=__version__,
        kill_switch_state=get_setting(db, "kill_switch_state", default="OFF") or "OFF",
        last_reconcile_at=get_setting(db, "last_reconcile_at"),
        last_reconcile_status=get_setting(db, "last_reconcile_status"),
        shadow_mode=get_setting(db, "shadow_mode", default="false") == "true",
        live_position_count=db.query(Position).filter(
            Position.closed_at.is_(None), Position.mode == "live"
        ).count(),
        alerts_health=alerts_health,
    )
