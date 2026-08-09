"""SSE endpoint for live event streaming."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.config import get_settings
from mrg.db import get_db
from mrg.events.bus import EventBus
from mrg.models import Position, Signal, Trade
from mrg.settings import get_setting


router = APIRouter(tags=["events"])


def _build_snapshot(db: Session) -> dict:
    open_position = db.query(Position).filter(Position.closed_at.is_(None)).first()
    recent_signals = (
        db.query(Signal).order_by(Signal.timestamp.desc()).limit(10).all()
    )
    recent_trades = (
        db.query(Trade).order_by(Trade.closed_at.desc()).limit(10).all()
    )
    settings = get_settings()
    return {
        "last_eval_at": datetime.now(timezone.utc).isoformat(),
        "last_candle_at": datetime.now(timezone.utc).isoformat(),
        "open_position": _serialize_position(open_position) if open_position else None,
        "recent_signals": [_serialize_signal(s) for s in recent_signals],
        "recent_trades": [_serialize_trade(t) for t in recent_trades],
        "mode": settings.mode,
        "kill_switch_state": get_setting(db, "kill_switch_state", default="OFF") or "OFF",
        "shadow_mode": get_setting(db, "shadow_mode", default="false") == "true",
        "last_reconcile_at": get_setting(db, "last_reconcile_at"),
        "last_reconcile_status": get_setting(db, "last_reconcile_status"),
    }


def _serialize_position(p: Position) -> dict:
    return {
        "id": p.id,
        "side": p.side,
        "remaining_units": p.remaining_units,
        "current_stop": p.current_stop,
    }


def _serialize_signal(s: Signal) -> dict:
    return {
        "id": s.id,
        "timestamp": s.timestamp,
        "type": s.type,
        "fired": bool(s.fired),
    }


def _serialize_trade(t: Trade) -> dict:
    return {
        "id": t.id,
        "closed_at": t.closed_at,
        "side": t.side,
        "pnl": t.pnl,
        "r_multiple": t.r_multiple,
    }


async def _event_stream(request: Request, bus: EventBus, db: Session):
    queue = bus.subscribe()
    types_str = request.query_params.get(
        "types", "trades,signals,regime,overview,position"
    )
    subscribed_types = set(types_str.split(","))

    snapshot = _build_snapshot(db)
    yield f"event: snapshot\ndata: {json.dumps(snapshot, default=str)}\n\n"

    try:
        while True:
            if await request.is_disconnected():
                break
            try:
                event_type, data = await asyncio.wait_for(queue.get(), timeout=15.0)
            except asyncio.TimeoutError:
                yield ":heartbeat\n\n"
                continue
            if event_type in subscribed_types or event_type == "dropped":
                yield f"event: {event_type}\ndata: {json.dumps(data, default=str)}\n\n"
    finally:
        bus.unsubscribe(queue)


@router.get("/api/events/stream")
async def stream_events(
    request: Request,
    user: str = Depends(require_auth),
    db: Session = Depends(get_db),
):
    bus: EventBus = request.app.state.bus
    return StreamingResponse(
        _event_stream(request, bus, db),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )