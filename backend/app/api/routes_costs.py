# ruff: noqa: N803 - runId matches the llm_usage document field name
"""AI cost audit routes: per-call usage and aggregated summaries.

Reads the ``llm_usage`` collection written by the pipeline runner
(``_persist_llm_usage``): one document per agent step with gateway actual
cost, generation id, tokens, latency, outcome, and tool-call counts.
Auth-gated like every other ``/api`` router; DB failures map to 503 via
the shared envelope.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import ValidationError
from pymongo.errors import PyMongoError

from app.api.deps import ContextDep, require_auth
from app.api.errors import BrokerApiError, ValidationApiError
from app.db.repositories import LlmUsageRepository
from app.logging_setup import log_extra
from app.services.credits import CreditsService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["ai-costs"], dependencies=[Depends(require_auth)])

GROUP_BYS = ("day", "agent", "model")


@router.get("/ai-costs")
async def list_ai_costs(
    ctx: ContextDep,
    runId: str | None = Query(default=None, max_length=200),
    agent: str | None = Query(default=None, max_length=200),
    model: str | None = Query(default=None, max_length=200),
    from_ms: int | None = Query(default=None, alias="from"),
    to_ms: int | None = Query(default=None, alias="to"),
    limit: int = Query(default=200, ge=1, le=500),
) -> list[dict[str, Any]]:
    """List LLM usage records, newest-first (run-scoped: oldest-first)."""
    repo = LlmUsageRepository(ctx.db)
    try:
        return await repo.list_usages(
            runId=runId,
            agent=agent,
            model=model,
            from_ms=from_ms,
            to_ms=to_ms,
            limit=limit,
        )
    except (PyMongoError, ValidationError) as exc:
        logger.warning("cost store unavailable", extra=log_extra(error=str(exc)))
        raise BrokerApiError("cost store unavailable") from exc


@router.get("/ai-costs/summary")
async def summarize_ai_costs(
    ctx: ContextDep,
    from_ms: int | None = Query(default=None, alias="from"),
    to_ms: int | None = Query(default=None, alias="to"),
    groupBy: str = Query(default="day"),
) -> dict[str, Any]:
    """Aggregate token/cost totals grouped by day, agent, or model."""
    if groupBy not in GROUP_BYS:
        raise ValidationApiError(f"groupBy must be one of {GROUP_BYS}")
    repo = LlmUsageRepository(ctx.db)
    try:
        return await repo.summary(from_ms=from_ms, to_ms=to_ms, group_by=groupBy)
    except PyMongoError as exc:
        logger.warning("cost store unavailable", extra=log_extra(error=str(exc)))
        raise BrokerApiError("cost store unavailable") from exc


@router.get("/ai-credits")
async def get_ai_credits(ctx: ContextDep) -> dict[str, Any]:
    """Current AI Gateway credit balance and lifetime spend (degraded when unreachable)."""
    credits = await CreditsService(ctx.settings).fetch()
    return {
        "balance": credits.balance,
        "totalUsed": credits.total_used,
        "source": credits.source,
        "error": credits.error,
    }


__all__ = ["router"]
