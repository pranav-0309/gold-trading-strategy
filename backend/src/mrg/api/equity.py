"""GET /api/equity — live (paper) or backtest equity curve."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.db import get_db
from mrg.paper.live_metrics import compute_equity_curve, compute_live_metrics


router = APIRouter(prefix="/api", tags=["equity"])


class EquityResponse(BaseModel):
    equity_curve: list[list]
    drawdown_curve: list[list]
    monthly_returns: list[list]
    metrics: dict


@router.get("/equity")
async def get_equity(
    user: str = Depends(require_auth),
    db: Session = Depends(get_db),
    mode: str = Query("paper", pattern="^(paper|live)$"),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
):
    if mode != "paper":
        raise HTTPException(501, "Live mode not yet implemented (Phase 3)")

    curve = compute_equity_curve(db, start_date=date_from, end_date=date_to)

    drawdown_curve: list[list] = []
    peak = -float("inf")
    for ts, equity in curve:
        peak = max(peak, equity)
        dd = (equity - peak) / peak if peak > 0 else 0.0
        drawdown_curve.append([ts, dd])

    monthly: list[list] = []
    by_month: dict[str, tuple[float, float]] = {}
    for ts, equity in curve:
        ym = ts[:7]
        if ym not in by_month:
            by_month[ym] = (equity, equity)
        else:
            by_month[ym] = (by_month[ym][0], equity)
    for ym, (first, last) in sorted(by_month.items()):
        ret = (last - first) / first if first > 0 else 0.0
        monthly.append([ym, ret])

    metrics = compute_live_metrics(db)

    return EquityResponse(
        equity_curve=[list(pair) for pair in curve],
        drawdown_curve=drawdown_curve,
        monthly_returns=monthly,
        metrics=metrics,
    )
