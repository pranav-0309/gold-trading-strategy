"""GET /api/regime — regime timeline + indicator overlays."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.db import get_db
from mrg.models import DailyIndicator
from mrg.models import RegimeState as RegimeStateRow


router = APIRouter(prefix="/api", tags=["regime"])


class RegimeState(BaseModel):
    date: str
    state: str
    tips_bullish: bool
    dxy_bullish: bool
    vix_bullish: bool
    persistent_days: int


class IndicatorPoint(BaseModel):
    date: str
    value: float
    extra: dict


class RegimeResponse(BaseModel):
    timeline: list[RegimeState]
    indicators: dict[str, list[IndicatorPoint]]
    stats: dict


@router.get("/regime")
async def get_regime(
    user: str = Depends(require_auth),
    db: Session = Depends(get_db),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
):
    if not date_from:
        date_from = (datetime.now() - timedelta(days=90)).date().isoformat()
    if not date_to:
        date_to = datetime.now().date().isoformat()

    timeline_rows = (
        db.query(RegimeStateRow)
        .filter(RegimeStateRow.date >= date_from, RegimeStateRow.date <= date_to)
        .order_by(RegimeStateRow.date.asc())
        .all()
    )

    indicator_rows = (
        db.query(DailyIndicator)
        .filter(DailyIndicator.date >= date_from, DailyIndicator.date <= date_to)
        .order_by(DailyIndicator.date.asc())
        .all()
    )

    indicators: dict[str, list[IndicatorPoint]] = {}
    for row in indicator_rows:
        indicators.setdefault(row.indicator, []).append(
            IndicatorPoint(
                date=row.date, value=row.value,
                extra=json.loads(row.extra_json) if row.extra_json else {},
            )
        )

    stats = {
        "days_bull": sum(1 for r in timeline_rows if r.state == "BULL"),
        "days_bear": sum(1 for r in timeline_rows if r.state == "BEAR"),
        "days_mixed": sum(1 for r in timeline_rows if r.state == "MIXED"),
    }

    return RegimeResponse(
        timeline=[RegimeState(
            date=r.date, state=r.state,
            tips_bullish=bool(r.tips_bullish), dxy_bullish=bool(r.dxy_bullish),
            vix_bullish=bool(r.vix_bullish), persistent_days=r.persistent_days,
        ) for r in timeline_rows],
        indicators=indicators,
        stats=stats,
    )