"""GET /api/signals — full signal log with context."""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.db import get_db
from mrg.models import Signal


router = APIRouter(prefix="/api", tags=["signals"])


class SignalSummary(BaseModel):
    id: str
    timestamp: str
    type: str
    side: str
    fired: bool
    reason: str
    context_json: dict
    position_id: Optional[str]


class SignalsResponse(BaseModel):
    signals: list[SignalSummary]
    total_count: int
    by_type: dict


@router.get("/signals")
async def list_signals(
    user: str = Depends(require_auth),
    db: Session = Depends(get_db),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    type: Optional[str] = None,
    side: Optional[str] = None,
    fired: Optional[int] = None,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    q = db.query(Signal)
    if date_from:
        q = q.filter(Signal.timestamp >= date_from)
    if date_to:
        q = q.filter(Signal.timestamp <= date_to)
    if type:
        q = q.filter(Signal.type == type)
    if side:
        q = q.filter(Signal.side == side)
    if fired is not None:
        q = q.filter(Signal.fired == fired)

    total = q.count()
    signals = q.order_by(Signal.timestamp.desc()).limit(limit).offset(offset).all()

    by_type: dict[str, int] = {}
    for s in signals:
        by_type[s.type] = by_type.get(s.type, 0) + 1

    return SignalsResponse(
        signals=[SignalSummary(
            id=s.id, timestamp=s.timestamp, type=s.type, side=s.side,
            fired=bool(s.fired), reason=s.reason,
            context_json=json.loads(s.context_json) if s.context_json else {},
            position_id=s.position_id,
        ) for s in signals],
        total_count=total,
        by_type=by_type,
    )