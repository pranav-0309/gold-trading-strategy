"""Kill switch: flatten all positions, halt the system."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Optional

from sqlalchemy.orm import Session

from mrg.data.oanda_client import OandaClient
from mrg.events.bus import bus
from mrg.models import AuditLog, Position
from mrg.settings import get_setting, set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class KillSwitchResult:
    closed_positions: int = 0
    close_results: list[dict] = field(default_factory=list)
    reason: Optional[str] = None


def get_kill_switch_state(db: Session) -> str:
    return get_setting(db, "kill_switch_state", default="OFF")


async def reset_kill_switch(db: Session) -> None:
    set_setting(db, "kill_switch_state", "OFF")
    bus.publish("kill_switch", {"state": "OFF", "reset_at": _now_iso()})
    # Phase 4: alert on kill switch state change
    try:
        from mrg.alerts import dispatcher
        await dispatcher.send("kill_switch_changed", {
            "state": "OFF",
            "reason": "USER",
            "closed_positions": 0,
        })
    except Exception:
        pass


async def pull_kill_switch(
    db: Session, oanda: OandaClient, *, reason: str = "USER",
) -> KillSwitchResult:
    """Flatten all open positions via OANDA, halt the system."""
    result = KillSwitchResult(reason=reason)

    open_positions = await oanda.get_positions()
    for oanda_pos in open_positions:
        side = "LONG" if oanda_pos.units > 0 else "SHORT"
        try:
            close = await oanda.close_position(
                instrument=oanda_pos.instrument, side=side, units="ALL",
            )
            result.close_results.append({
                "instrument": oanda_pos.instrument,
                "side": side,
                "status": close.status,
                "order_id": close.order_id,
            })
            result.closed_positions += 1
        except Exception as exc:
            result.close_results.append({
                "instrument": oanda_pos.instrument,
                "side": side,
                "status": "ERROR",
                "error": str(exc)[:200],
            })

    for local_pos in db.query(Position).filter(
        Position.closed_at.is_(None), Position.mode == "live",
    ).all():
        local_pos.closed_at = _now_iso()

    pending = await oanda.get_pending_orders()
    for order in pending:
        try:
            await oanda.cancel_order(order_id=str(order["id"]))
        except Exception:
            pass

    set_setting(db, "kill_switch_state", "ON")

    db.add(AuditLog(
        timestamp=_now_iso(), component="LIVE", level="CRITICAL",
        message="kill_switch_pulled",
        context_json=json.dumps({
            "reason": reason,
            "closed_positions": result.closed_positions,
            "cancelled_pending": len(pending),
        }),
    ))
    db.commit()

    bus.publish("kill_switch", {
        "state": "ON",
        "pulled_at": _now_iso(),
        "closed_positions": result.closed_positions,
        "reason": reason,
    })
    # Phase 4: alert on kill switch state change (state=ON)
    try:
        from mrg.alerts import dispatcher
        await dispatcher.send("kill_switch_changed", {
            "state": "ON",
            "reason": reason,
            "closed_positions": result.closed_positions,
        })
    except Exception:
        pass
    return result
