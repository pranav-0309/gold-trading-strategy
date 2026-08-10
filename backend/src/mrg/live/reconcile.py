"""5-minute reconciliation: compare local positions to OANDA state."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from mrg.data.oanda_client import OandaClient
from mrg.events.bus import bus
from mrg.models import AuditLog, LiveOrder, Position
from mrg.settings import set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _instrument_for(db: Session, pos: Position) -> str | None:
    """Map a local Position to its OANDA instrument via LiveOrder.

    Returns None when the position has no oanda_order_id or no matching order.
    """
    if not pos.oanda_order_id:
        return None
    order = db.query(LiveOrder).filter_by(oanda_order_id=pos.oanda_order_id).first()
    return order.instrument if order else None


@dataclass
class ReconcileResult:
    mismatches: list[dict] = field(default_factory=list)
    status: str = "OK"


async def reconcile_positions(db: Session, oanda: OandaClient) -> ReconcileResult:
    """Compare local positions vs OANDA. Update local; log mismatches.

    Per spec §4.1 -- alert-only on oanda_only (do not auto-flatten).
    """
    local = db.query(Position).filter(
        Position.closed_at.is_(None), Position.mode == "live",
    ).all()
    oanda_positions_raw = await oanda.get_positions()
    oanda_by_inst = {p.instrument: p for p in oanda_positions_raw}

    local_inst_map: dict[str, str | None] = {p.id: _instrument_for(db, p) for p in local}
    local_instruments = {inst for inst in local_inst_map.values() if inst is not None}

    mismatches: list[dict] = []

    for inst, oanda_pos in oanda_by_inst.items():
        if inst not in local_instruments:
            db.add(Position(
                id=str(uuid.uuid4()),
                opened_at=_now_iso(), closed_at=None,
                side="LONG" if oanda_pos.units > 0 else "SHORT",
                original_units=abs(int(oanda_pos.units)),
                remaining_units=abs(int(oanda_pos.units)),
                entry_price=oanda_pos.avg_price, exit_price=None,
                initial_stop=oanda_pos.avg_price, current_stop=oanda_pos.avg_price,
                trim_count=0, realized_pnl=None,
                regime_at_entry="UNKNOWN", regime_at_exit=None, run_id=None,
                mode="live", oanda_order_id=None,
            ))
            mismatches.append({"type": "oanda_only", "instrument": inst})
            db.add(AuditLog(
                timestamp=_now_iso(), component="LIVE", level="CRITICAL",
                message="phantom_position_found_on_oanda",
                context_json=json.dumps({"instrument": inst, "units": oanda_pos.units}),
            ))

    for pos in local:
        pos_inst = local_inst_map[pos.id]
        if pos_inst is not None and pos_inst in oanda_by_inst:
            continue
        pos.closed_at = _now_iso()
        mismatches.append({"type": "local_only", "instrument": pos_inst})
        db.add(AuditLog(
            timestamp=_now_iso(), component="LIVE", level="WARNING",
            message="position_closed_externally_on_oanda",
            context_json=json.dumps({
                "instrument": pos_inst, "position_id": pos.id,
            }),
        ))

    db.commit()

    if any(m["type"] == "oanda_only" for m in mismatches):
        status = "CRITICAL"
    elif mismatches:
        status = "WARN"
    else:
        status = "OK"

    set_setting(db, "last_reconcile_at", _now_iso())
    set_setting(db, "last_reconcile_status", status)

    bus.publish("reconciliation", {
        "checked_at": _now_iso(),
        "status": status,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    })

    # Phase 4: alert on reconciliation mismatch
    if status != "OK":
        try:
            from mrg.alerts import dispatcher
            await dispatcher.send("reconciliation_mismatch", {
                "status": status,
                "mismatch_count": len(mismatches),
                "mismatches": mismatches,
            })
        except Exception:
            pass  # never let alert dispatch crash the reconcile

    return ReconcileResult(mismatches=mismatches, status=status)
