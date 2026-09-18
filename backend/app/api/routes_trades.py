"""Closed-trades route: newest-first listing over the ``trades`` collection.

Thin over :meth:`app.live.repository.TradeLifecycleRepository.list_closed`.
Auth-gated like every other ``/api`` router; errors use the shared JSON
envelope (bad filter value → 422, DB failure → 503).

Filter/query convention mirrors ``GET /api/agent-runs`` (``from``/``to``
aliases, limit default 50 max 200, manual 422 on bad enum values). The
``from``/``to`` window bounds ``closedAt``. ``session`` matches exact known
sessions only (``asian | london | newyork | rollover``): ``session=unknown``
is rejected with 422 even though stored adopted legs carry ``"unknown"`` and
pass it through on the ``Trade.session`` field.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pymongo.errors import PyMongoError

from app.api.deps import ContextDep, require_auth
from app.api.errors import BrokerApiError, ValidationApiError
from app.live.repository import (
    KNOWN_TRADE_SESSIONS,
    TRADE_DIRECTIONS,
    TRADE_OUTCOMES,
    TradeLifecycleRepository,
)

router = APIRouter(prefix="/api", tags=["trades"], dependencies=[Depends(require_auth)])

DEFAULT_TRADES_LIMIT = 50
MAX_TRADES_LIMIT = 200


@router.get("/trades")
async def list_trades(
    ctx: ContextDep,
    direction: str | None = Query(default=None),
    outcome: str | None = Query(default=None),
    session: str | None = Query(default=None),
    from_ms: int | None = Query(default=None, alias="from"),
    to_ms: int | None = Query(default=None, alias="to"),
    limit: int = Query(default=DEFAULT_TRADES_LIMIT, ge=1, le=MAX_TRADES_LIMIT),
) -> list[dict[str, Any]]:
    """Newest-first closed trades (open legs excluded, ``id`` is the ticket)."""
    if direction is not None and direction not in TRADE_DIRECTIONS:
        raise ValidationApiError(f"direction must be one of {TRADE_DIRECTIONS}")
    if outcome is not None and outcome not in TRADE_OUTCOMES:
        raise ValidationApiError(f"outcome must be one of {TRADE_OUTCOMES}")
    if session is not None and session not in KNOWN_TRADE_SESSIONS:
        raise ValidationApiError(f"session must be one of {KNOWN_TRADE_SESSIONS}")
    repo = TradeLifecycleRepository(ctx.db)
    try:
        return await repo.list_closed(
            direction=direction,
            outcome=outcome,
            session=session,
            from_ms=from_ms,
            to_ms=to_ms,
            limit=limit,
        )
    except PyMongoError as exc:
        raise BrokerApiError(f"trade store unavailable: {exc}") from exc


__all__ = ["router"]
