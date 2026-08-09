"""GET /api/trades — filterable trade log."""
from __future__ import annotations

import csv
import io
from typing import Optional

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.db import get_db
from mrg.models import Trade


router = APIRouter(prefix="/api", tags=["trades"])


class TradeSummary(BaseModel):
    id: str
    position_id: str
    opened_at: str
    closed_at: str
    side: str
    units: int
    entry_price: float
    exit_price: float
    pnl: float
    r_multiple: Optional[float]
    regime_at_entry: str
    regime_at_exit: str
    exit_reason: str


class TradesResponse(BaseModel):
    trades: list[TradeSummary]
    total_count: int
    pnl_summary: dict


@router.get("/trades")
async def list_trades(
    user: str = Depends(require_auth),
    db: Session = Depends(get_db),
    mode: Optional[str] = Query(None, pattern="^(paper|live)$"),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    side: Optional[str] = None,
    regime: Optional[str] = None,
    exit_reason: Optional[str] = None,
    format: str = "json",
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    q = db.query(Trade).filter(Trade.run_id.is_(None))  # default: paper trades (excludes backtests)
    if mode:
        q = q.filter(Trade.mode == mode)
    if date_from:
        q = q.filter(Trade.closed_at >= date_from)
    if date_to:
        q = q.filter(Trade.closed_at <= date_to)
    if side:
        q = q.filter(Trade.side == side)
    if regime:
        q = q.filter((Trade.regime_at_entry == regime) | (Trade.regime_at_exit == regime))
    if exit_reason:
        q = q.filter(Trade.exit_reason == exit_reason)

    total = q.count()
    trades = q.order_by(Trade.closed_at.desc()).limit(limit).offset(offset).all()

    if format == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["id", "position_id", "opened_at", "closed_at", "side", "units",
                         "entry_price", "exit_price", "pnl", "r_multiple",
                         "regime_at_entry", "regime_at_exit", "exit_reason"])
        for t in trades:
            writer.writerow([t.id, t.position_id, t.opened_at, t.closed_at, t.side, t.units,
                             t.entry_price, t.exit_price, t.pnl, t.r_multiple,
                             t.regime_at_entry, t.regime_at_exit, t.exit_reason])
        return Response(content=buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": "attachment; filename=trades.csv"})

    pnl_summary = {
        "total_pnl": sum(t.pnl for t in trades),
        "wins": sum(1 for t in trades if t.pnl > 0),
        "losses": sum(1 for t in trades if t.pnl <= 0),
    }
    return TradesResponse(
        trades=[TradeSummary(
            id=t.id, position_id=t.position_id, opened_at=t.opened_at, closed_at=t.closed_at,
            side=t.side, units=t.units, entry_price=t.entry_price, exit_price=t.exit_price,
            pnl=t.pnl, r_multiple=t.r_multiple, regime_at_entry=t.regime_at_entry,
            regime_at_exit=t.regime_at_exit, exit_reason=t.exit_reason,
        ) for t in trades],
        total_count=total,
        pnl_summary=pnl_summary,
    )
