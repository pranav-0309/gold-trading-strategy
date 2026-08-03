"""GET /api/overview — Overview page data.

Requires env-var basic auth. Returns the current regime state, the last 4H
candle close, and a system health snapshot.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends

from mrg import __version__
from mrg.api.health import _last_audit_at, _last_candle_age_seconds
from mrg.auth import require_basic_auth
from mrg.config import get_settings
from mrg.db import get_db
from mrg.models import Candle, RegimeState
from mrg.schemas import HealthComponentStatus, OverviewResponse

router = APIRouter()


@router.get("/overview", response_model=OverviewResponse)
def overview(
    _user: Annotated[str, Depends(require_basic_auth)],
    db=Depends(get_db),
) -> OverviewResponse:
    settings = get_settings()

    # Latest regime
    regime_row = db.query(RegimeState).order_by(RegimeState.date.desc()).first()
    regime_payload = None
    if regime_row is not None:
        regime_payload = {
            "date": regime_row.date,
            "state": regime_row.state,
            "persistent_days": regime_row.persistent_days,
            "tips_value": regime_row.tips_value,
            "tips_20d_change": regime_row.tips_20d_change,
            "dxy_value": regime_row.dxy_value,
            "dxy_sma": regime_row.dxy_sma,
            "vix_value": regime_row.vix_value,
            "vix_5d_change": regime_row.vix_5d_change,
            "tips_bullish": bool(regime_row.tips_bullish),
            "dxy_bullish": bool(regime_row.dxy_bullish),
            "vix_bullish": bool(regime_row.vix_bullish),
        }

    # Latest 4H candle
    candle = (
        db.query(Candle)
        .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
        .order_by(Candle.timestamp.desc())
        .first()
    )
    last_close_payload = None
    if candle is not None:
        last_close_payload = {
            "instrument": candle.instrument,
            "granularity": candle.granularity,
            "timestamp": candle.timestamp,
            "open": candle.open,
            "high": candle.high,
            "low": candle.low,
            "close": candle.close,
            "volume": candle.volume,
        }

    system = HealthComponentStatus(
        database="ok",
        oanda_api="unknown",
        last_candle_age_seconds=_last_candle_age_seconds(db),
        last_regime_eval_at=_last_audit_at(db, "eval_regime_done"),
        last_signal_eval_at=_last_audit_at(db, "eval_signal_done"),
        open_positions=0,
    ).model_dump()

    return OverviewResponse(
        regime=regime_payload,
        last_close=last_close_payload,
        system=system,
        mode=settings.mode,
        version=__version__,
    )
