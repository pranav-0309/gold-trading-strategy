"""Live trading API: /api/live/* — account, positions, kill switch, close, reconcile, pnl."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.config import get_settings
from mrg.db import get_db
from mrg.live.daily_pnl import (
    check_shadow_cap,
    compute_daily_pnl,
    compute_month_pnl,
    compute_trailing_30d_dd,
    compute_week_pnl,
)
from mrg.models import Candle, Position
from mrg.schemas import (
    DailyPnlResponse,
    LiveAccountResponse,
    LivePositionItem,
    LivePositionsResponse,
    ShadowCapStatus,
)
from mrg.settings import get_setting


router = APIRouter(prefix="/api/live", tags=["live"])


_INSTRUMENT = "XAU_USD"
_GRANULARITY = "H4"


@router.get("/account", response_model=LiveAccountResponse)
def get_live_account(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> LiveAccountResponse:
    settings = get_settings()
    return LiveAccountResponse(
        account_id=settings.oanda_account_id,
        balance=float(get_setting(db, "live_account_balance", default="0") or 0),
        currency=get_setting(db, "live_account_currency", default="USD") or "USD",
        margin_used=float(get_setting(db, "live_account_margin_used", default="0") or 0),
        margin_available=float(get_setting(db, "live_account_margin_available", default="0") or 0),
        unrealized_pnl=float(get_setting(db, "live_account_unrealized_pnl", default="0") or 0),
        tradeable=get_setting(db, "live_account_tradeable", default="false") == "true",
        last_updated_at=get_setting(db, "live_poll_at"),
    )


@router.get("/positions", response_model=LivePositionsResponse)
def get_live_positions(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> LivePositionsResponse:
    positions = db.query(Position).filter(
        Position.closed_at.is_(None), Position.mode == "live",
    ).all()
    items: list[LivePositionItem] = []
    for p in positions:
        last = (
            db.query(Candle)
            .filter(Candle.instrument == _INSTRUMENT, Candle.granularity == _GRANULARITY)
            .order_by(Candle.timestamp.desc())
            .first()
        )
        if last:
            if p.side == "LONG":
                unrealized = (last.close - p.entry_price) * p.remaining_units
            else:
                unrealized = (p.entry_price - last.close) * p.remaining_units
        else:
            unrealized = 0.0
        items.append(LivePositionItem(
            id=p.id, instrument=_INSTRUMENT, side=p.side,
            units=p.remaining_units, avg_price=p.entry_price,
            unrealized_pnl=unrealized, current_stop=p.current_stop,
            opened_at=p.opened_at,
        ))
    return LivePositionsResponse(positions=items)


@router.get("/daily-pnl", response_model=DailyPnlResponse)
def get_daily_pnl(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> DailyPnlResponse:
    today = datetime.now(UTC).date()
    shadow = check_shadow_cap(db, today=today)
    shadow_enabled = get_setting(db, "shadow_mode") == "true"
    return DailyPnlResponse(
        today=compute_daily_pnl(db, today=today),
        week=compute_week_pnl(db, today=today),
        month=compute_month_pnl(db, today=today),
        trailing_30d_dd=compute_trailing_30d_dd(db, today=today),
        shadow_cap_status=ShadowCapStatus(
            enabled=shadow_enabled,
            total_pnl=shadow.total,
            cap=shadow.cap,
        ),
    )