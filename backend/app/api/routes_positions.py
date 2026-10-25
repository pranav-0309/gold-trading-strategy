"""Open-positions endpoint.

``currentPrice`` is the last observed price for the position's symbol. There is no
persisted tick cache to read, so the freshest in-process price is the forming M1
bar's ``close`` in the shared :class:`~app.market.aggregator.BarAggregator` — that
bar is built from the most recent tick's bid. When the aggregator holds no state
for the symbol (before the first tick, or after a restart) the route falls back to
the position's own ``price_open``, which keeps the DTO well-formed rather than
inventing a price.

``method`` is joined from the open trade leg so the UI can badge the strategy. The
join is best-effort: a trades-store read failure degrades to no badges, never a 500.
"""

import logging

from fastapi import APIRouter, Depends

from app.api.deps import ContextDep, require_auth
from app.broker.base import PositionData
from app.db.models import Position
from app.timeframes import Timeframe

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["positions"], dependencies=[Depends(require_auth)])

_LATEST_PRICE_TIMEFRAME: Timeframe = "M1"


def _current_price(ctx: ContextDep, position: PositionData) -> float:
    """Return the latest known price for ``position``'s symbol, else its entry."""
    forming = ctx.aggregator.forming(position.symbol, _LATEST_PRICE_TIMEFRAME)
    if forming is None:
        return position.price_open
    return forming.close


async def _leg_methods(ctx: ContextDep) -> dict[str, str | None]:
    """Return ``{ticket: strategy method}`` for the open trade legs (read once)."""
    try:
        legs = await ctx.trades.list_open()
    except Exception:
        logger.warning(
            "Open-leg method join failed; positions render without strategy badges",
            exc_info=True,
        )
        return {}
    return {str(leg["ticket"]): leg.get("method") for leg in legs if leg.get("ticket") is not None}


@router.get("/positions", response_model=list[Position])
async def list_positions(ctx: ContextDep) -> list[Position]:
    """Return every open position mapped onto the contract ``Position`` DTO."""
    account = await ctx.broker.account_info()
    positions = await ctx.broker.positions()
    methods = await _leg_methods(ctx) if positions else {}
    return [
        ctx.account.to_position(
            position,
            _current_price(ctx, position),
            account.equity,
            method=methods.get(str(position.ticket)),
        )
        for position in positions
    ]


__all__ = ["router"]
