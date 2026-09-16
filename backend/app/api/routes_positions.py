"""Open-positions endpoint.

``currentPrice`` is the last observed price for the position's symbol. There is no
persisted tick cache to read, so the freshest in-process price is the forming M1
bar's ``close`` in the shared :class:`~app.market.aggregator.BarAggregator` — that
bar is built from the most recent tick's bid. When the aggregator holds no state
for the symbol (before the first tick, or after a restart) the route falls back to
the position's own ``price_open``, which keeps the DTO well-formed rather than
inventing a price.
"""

from fastapi import APIRouter, Depends

from app.api.deps import ContextDep, require_auth
from app.broker.base import PositionData
from app.db.models import Position
from app.timeframes import Timeframe

router = APIRouter(prefix="/api", tags=["positions"], dependencies=[Depends(require_auth)])

_LATEST_PRICE_TIMEFRAME: Timeframe = "M1"


def _current_price(ctx: ContextDep, position: PositionData) -> float:
    """Return the latest known price for ``position``'s symbol, else its entry."""
    forming = ctx.aggregator.forming(position.symbol, _LATEST_PRICE_TIMEFRAME)
    if forming is None:
        return position.price_open
    return forming.close


@router.get("/positions", response_model=list[Position])
async def list_positions(ctx: ContextDep) -> list[Position]:
    """Return every open position mapped onto the contract ``Position`` DTO."""
    account = await ctx.broker.account_info()
    positions = await ctx.broker.positions()
    return [
        ctx.account.to_position(position, _current_price(ctx, position), account.equity)
        for position in positions
    ]


__all__ = ["router"]
