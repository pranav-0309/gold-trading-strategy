"""Historical candle endpoint.

Bars are read from ``ticks_ohlc`` through :class:`~app.db.repositories.OhlcRepository`
and converted to the contract ``Candle``; the repository already returns them
oldest-first, which is the order the chart expects.

The ``timeframe`` query parameter is typed as the ``CANDLE_TIMEFRAMES`` literal
union, so FastAPI documents the exact accepted values in the OpenAPI schema and
rejects anything else with a 422 before the handler runs. ``M1`` is deliberately
excluded: it is a valid :data:`~app.timeframes.Timeframe` but the contract's
``Timeframe`` union (and therefore the chart) only covers M5/M15/H1/H4.
"""

from typing import Annotated, Literal, get_args

from fastapi import APIRouter, Depends, Query

from app.api.deps import ContextDep, require_auth
from app.db.models import Candle
from app.timeframes import CANDLE_TIMEFRAMES

router = APIRouter(prefix="/api", tags=["history"], dependencies=[Depends(require_auth)])

# Mirrors ``app.timeframes.CANDLE_TIMEFRAMES`` exactly. It is spelled out rather
# than unpacked from that tuple because mypy rejects ``Literal[*tuple]``; the
# module-level check below keeps the two from drifting apart.
CandleTimeframe = Literal["M5", "M15", "H1", "H4"]

if get_args(CandleTimeframe) != CANDLE_TIMEFRAMES:
    msg = "CandleTimeframe must mirror app.timeframes.CANDLE_TIMEFRAMES"
    raise RuntimeError(msg)

DEFAULT_LIMIT = 500
MAX_LIMIT = 2000


@router.get("/history", response_model=list[Candle])
async def history(
    ctx: ContextDep,
    timeframe: CandleTimeframe = "M5",
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> list[Candle]:
    """Return the newest ``limit`` candles of ``timeframe``, oldest first.

    When ``before`` (Unix seconds, exclusive) is given, return the newest
    ``limit`` candles with open time strictly before it instead.
    """
    if before is None:
        bars = await ctx.ohlc.get_latest(ctx.settings.mt5_symbol_gold, timeframe, limit)
    else:
        bars = await ctx.ohlc.get_latest_before(
            ctx.settings.mt5_symbol_gold, timeframe, before, limit
        )
    return [
        Candle(
            time=bar.time,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=bar.volume,
        )
        for bar in bars
    ]


__all__ = ["CandleTimeframe", "router"]
