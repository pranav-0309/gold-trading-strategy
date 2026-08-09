"""Telegram alerts API endpoints — status, test, discover."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from mrg.alerts import dispatcher
from mrg.auth import require_auth
from mrg.config import get_settings
from mrg.db import get_db
from mrg.schemas import (
    AlertsDiscoverResponse,
    AlertsStatusResponse,
    AlertsTestResponse,
)
from mrg.settings import get_setting, set_setting_no_audit
from mrg.utils import iso_utc, now_utc

router = APIRouter()


@router.get("/api/alerts/status", response_model=AlertsStatusResponse)
def alerts_status(
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[str, Depends(require_auth)],
) -> AlertsStatusResponse:
    settings = get_settings()
    return AlertsStatusResponse(
        enabled=settings.alerts_enabled,
        bot_token_configured=bool(settings.telegram_bot_token),
        chat_id=get_setting(db, "telegram_chat_id", default="") or "",
        chat_id_discovered_at=get_setting(db, "telegram_chat_id_discovered_at"),
        last_alert_at=get_setting(db, "last_alert_at"),
        last_alert_event_type=get_setting(db, "last_alert_event_type"),
        last_alert_status=get_setting(db, "last_alert_status"),
    )


@router.post("/api/alerts/test", response_model=AlertsTestResponse)
async def alerts_test(
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[str, Depends(require_auth)],
) -> AlertsTestResponse:
    chat_id = get_setting(db, "telegram_chat_id", default="")
    if not chat_id:
        return AlertsTestResponse(status="NO_CHAT_ID")
    result = await dispatcher.test_send()
    return AlertsTestResponse(status=result.status, message_id=result.message_id, error=result.error)


@router.post("/api/alerts/discover", response_model=AlertsDiscoverResponse)
async def alerts_discover(
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[str, Depends(require_auth)],
) -> AlertsDiscoverResponse:
    chat_id = await dispatcher.discover_chat_id()
    if not chat_id:
        return AlertsDiscoverResponse(chat_id="", sent_test=False, error="no_updates")
    set_setting_no_audit(db, "telegram_chat_id", chat_id)
    set_setting_no_audit(db, "telegram_chat_id_discovered_at", iso_utc(now_utc()))
    db.commit()
    bot = dispatcher._get_bot()
    sent = False
    if bot is not None:
        try:
            await bot.send_message(chat_id=chat_id, text="✅ MRG connected. You'll receive alerts here.")
            sent = True
        except Exception:
            sent = False
    return AlertsDiscoverResponse(chat_id=chat_id, sent_test=sent)
