"""Backtest job routes: enqueue, poll, history, cancel (plan §10).

Thin over :class:`~app.backtest.runner.BacktestRunner`, which owns the
``queued → running → complete | failed | cancelled`` lifecycle. ``POST``
validates the run window against stored M15 history (at least one bar in
range, else 422) only for cache-only runs (``autoBackfill=false``); with
auto-backfill (the default) the runner fills the gaps itself, so an empty
probe enqueues instead of rejecting; the ``BacktestParams`` body itself enforces the contract
union timeframes and the non-empty session windows before this module runs.
Error mapping: unknown id → 404, terminal-run cancel or a second run while
one is active → 409, semantic validation → 422.
"""

from typing import Any

from fastapi import APIRouter, Depends, Query
from pymongo.errors import PyMongoError

from app.api.deps import ContextDep, require_auth
from app.api.errors import (
    BrokerApiError,
    ConflictError,
    NotFoundError,
    ValidationApiError,
)
from app.backtest.runner import (
    BacktestNotFoundError,
    BacktestParams,
    BacktestStateError,
    BacktestValidationError,
    ConcurrencyBusy,
    _parse_range,
)

router = APIRouter(prefix="/api", tags=["backtests"], dependencies=[Depends(require_auth)])

DEFAULT_HISTORY_LIMIT = 50
MAX_HISTORY_LIMIT = 200


def _probe_range(date_from: str, date_to: str) -> tuple[int, int] | None:
    """Parse the run window to epoch seconds for the history-bounds probe.

    Reuses :func:`app.backtest.runner._parse_range` so the probe and the
    runner share one date parser. Returns None when the strings are
    unparsable or inverted — that canonical validation belongs to
    :meth:`BacktestRunner.start`, which raises ``BacktestValidationError``
    (422) for both cases.
    """
    try:
        return _parse_range(date_from, date_to)
    except BacktestValidationError:
        return None


@router.post("/backtests")
async def start_backtest(params: BacktestParams, ctx: ContextDep) -> dict[str, Any]:
    """Validate the window against stored history, enqueue the run, return it."""
    symbol = ctx.settings.mt5_symbol_gold
    window = _probe_range(params.dateFrom, params.dateTo)
    if window is not None and not params.autoBackfill:
        # Cache-only runs need stored M15 up front; with auto-backfill the
        # runner fills the gaps itself, so an empty probe must not 422 here.
        try:
            probe = await ctx.ohlc.get_range(symbol, "M15", window[0], window[1], limit=1)
        except PyMongoError as exc:
            raise BrokerApiError(f"history store unavailable: {exc}") from exc
        if not probe:
            raise ValidationApiError(
                f"date range {params.dateFrom!r}..{params.dateTo!r} "
                f"has no stored M15 history for {symbol}"
            )
    try:
        run_id = await ctx.backtest.start(params, symbol=symbol)
    except ConcurrencyBusy as exc:
        raise ConflictError(str(exc)) from exc
    except BacktestValidationError as exc:
        raise ValidationApiError(str(exc)) from exc
    except PyMongoError as exc:
        raise BrokerApiError(f"backtest store unavailable: {exc}") from exc
    try:
        return await ctx.backtest.get(run_id)
    except PyMongoError as exc:
        raise BrokerApiError(f"backtest store unavailable: {exc}") from exc


@router.get("/backtests")
async def list_backtests(
    ctx: ContextDep,
    limit: int = Query(default=DEFAULT_HISTORY_LIMIT, ge=1, le=MAX_HISTORY_LIMIT),
) -> list[dict[str, Any]]:
    """Return newest-first run summaries (curves/trades omitted for weight)."""
    try:
        return await ctx.backtest.list_runs(limit)
    except PyMongoError as exc:
        raise BrokerApiError(f"backtest store unavailable: {exc}") from exc


@router.get("/backtests/{run_id}")
async def get_backtest(run_id: str, ctx: ContextDep) -> dict[str, Any]:
    """Return one run: progress while running, error payload when failed."""
    try:
        return await ctx.backtest.get(run_id)
    except BacktestNotFoundError as exc:
        raise NotFoundError(str(exc)) from exc
    except PyMongoError as exc:
        raise BrokerApiError(f"backtest store unavailable: {exc}") from exc


@router.delete("/backtests/{run_id}")
async def cancel_backtest(run_id: str, ctx: ContextDep) -> dict[str, Any]:
    """Cancel a queued/running run; terminal runs are immutable (409)."""
    try:
        return await ctx.backtest.cancel(run_id)
    except BacktestNotFoundError as exc:
        raise NotFoundError(str(exc)) from exc
    except BacktestStateError as exc:
        raise ConflictError(str(exc)) from exc
    except PyMongoError as exc:
        raise BrokerApiError(f"backtest store unavailable: {exc}") from exc


__all__ = ["router"]
