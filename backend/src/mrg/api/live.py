"""Live trading API: /api/live/* — account, positions, kill switch, close, reconcile, pnl."""
from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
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
from mrg.live.killswitch import pull_kill_switch
from mrg.live.reconcile import reconcile_positions
from mrg.models import Candle, Position
from mrg.schemas import (
    DailyPnlResponse,
    KillSwitchConfirm,
    KillSwitchConfirmResponse,
    KillSwitchInitResponse,
    LiveAccountResponse,
    LivePositionItem,
    LivePositionsResponse,
    ReconcileMismatch,
    ReconcileResponse,
    ShadowCapStatus,
)
from mrg.settings import get_setting, set_setting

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


def _new_kill_switch_token() -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(UTC) + timedelta(seconds=60)).isoformat()
    return token, expires


@router.post("/close-all/init", response_model=KillSwitchInitResponse)
def init_close_all(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> KillSwitchInitResponse:
    token, expires = _new_kill_switch_token()
    set_setting(db, "kill_switch_init_token", f"{token}:{expires}")
    db.commit()
    return KillSwitchInitResponse(token=token, expires_at=expires)


@router.post("/close-all/confirm", response_model=KillSwitchConfirmResponse)
def confirm_close_all(
    body: KillSwitchConfirm,
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> KillSwitchConfirmResponse:
    if body.typed != "KILL":
        raise HTTPException(400, "Confirmation text must be exactly 'KILL'")
    stored = get_setting(db, "kill_switch_init_token")
    if stored is None or not stored.startswith(body.token + ":"):
        raise HTTPException(400, "Invalid or expired token")
    set_setting(db, "kill_switch_init_token", "")
    db.commit()

    settings = get_settings()
    from mrg.data.oanda_client import OandaClient
    oanda = OandaClient(
        api_key=settings.oanda_api_key,
        account_id=settings.oanda_account_id,
        base_url=settings.oanda_base_url,
    )
    result = asyncio.run(pull_kill_switch(db, oanda))
    return KillSwitchConfirmResponse(
        closed_positions=result.closed_positions, kill_switch_state="ON",
    )


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _do_reconcile(
    db: Annotated[Session, Depends(get_db)],
) -> ReconcileResponse:
    settings = get_settings()
    from mrg.data.oanda_client import OandaClient
    oanda = OandaClient(
        api_key=settings.oanda_api_key,
        account_id=settings.oanda_account_id,
        base_url=settings.oanda_base_url,
    )
    result = asyncio.run(reconcile_positions(db, oanda))
    return ReconcileResponse(
        status=result.status,
        checked_at=get_setting(db, "last_reconcile_at") or _now_iso(),
        mismatches=[ReconcileMismatch(**m) for m in result.mismatches],
    )


@router.post("/reconcile", response_model=ReconcileResponse)
def trigger_reconcile_post(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> ReconcileResponse:
    return _do_reconcile(db)


@router.get("/reconcile", response_model=ReconcileResponse)
def trigger_reconcile_get(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> ReconcileResponse:
    return _do_reconcile(db)
