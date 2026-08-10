"""Settings API: GET, PUT (with audit), POST run-now."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.config import get_settings
from mrg.db import get_db
from mrg.models import AuditLog
from mrg.schemas import RunNowRequest, SettingsResponse, SettingsUpdate
from mrg.settings import get_setting, set_setting


router = APIRouter(prefix="/api/settings", tags=["settings"])


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _to_bool(s: str | None) -> bool:
    return s == "true"


@router.get("", response_model=SettingsResponse)
def get_settings_route(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> SettingsResponse:
    settings = get_settings()
    return SettingsResponse(
        mode=settings.mode,
        kill_switch_state=get_setting(db, "kill_switch_state", default="OFF"),
        shadow_mode=_to_bool(get_setting(db, "shadow_mode", default="false")),
        shadow_daily_loss_cap_usd=float(
            get_setting(db, "shadow_daily_loss_cap_usd", default="5.0")
        ),
        max_units_cap=int(get_setting(db, "max_units_cap", default="100")),
        last_reconcile_at=get_setting(db, "last_reconcile_at"),
        last_reconcile_status=get_setting(db, "last_reconcile_status"),
        telegram_chat_id=get_setting(db, "telegram_chat_id", default="") or "",
        alerts_enabled=settings.alerts_enabled,
    )


@router.put("", response_model=SettingsResponse)
async def put_settings(
    body: SettingsUpdate,
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> SettingsResponse:
    updates: list[tuple[str, str]] = []
    if body.kill_switch_state is not None:
        if body.kill_switch_state == "ON":
            raise HTTPException(400, "To enable kill switch, use /api/live/close-all/init")
        if body.kill_switch_state == "OFF":
            from mrg.live.killswitch import reset_kill_switch
            await reset_kill_switch(db)
        else:
            raise HTTPException(400, "kill_switch_state must be 'ON' or 'OFF'")
    if body.shadow_mode is not None:
        updates.append(("shadow_mode", "true" if body.shadow_mode else "false"))
    if body.shadow_daily_loss_cap_usd is not None:
        if body.shadow_daily_loss_cap_usd <= 0:
            raise HTTPException(400, "shadow_daily_loss_cap_usd must be > 0")
        updates.append(("shadow_daily_loss_cap_usd", str(body.shadow_daily_loss_cap_usd)))
    if body.max_units_cap is not None:
        if body.max_units_cap <= 0:
            raise HTTPException(400, "max_units_cap must be > 0")
        updates.append(("max_units_cap", str(body.max_units_cap)))

    for key, value in updates:
        set_setting(db, key, value)

    db.add(AuditLog(
        timestamp=_now_iso(), component="API", level="INFO",
        message="settings_updated",
        context_json=json.dumps({"keys": [k for k, _ in updates]}),
    ))
    db.commit()

    return get_settings_route(_user, db)


@router.post("/run-now")
def run_now(
    _user: Annotated[str, Depends(require_auth)],
    body: RunNowRequest | None = None,
) -> dict[str, Any]:
    from mrg.jobs.scheduler import _run_eval_signal
    import asyncio
    asyncio.run(_run_eval_signal())
    return {"triggered_at": _now_iso()}
