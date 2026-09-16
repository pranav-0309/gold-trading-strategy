"""Liveness and readiness endpoints.

Both routes are public: an orchestrator must be able to probe the process before
it holds a dashboard token, so neither carries the bearer-token dependency. They
are also mounted at the root rather than under ``/api``, matching the route table
in plan §11.

``/health`` is a constant liveness answer. ``/health/ready`` is the
machine-readable readiness report from plan §13. Readiness is a *report*, not a
gate: it always answers HTTP 200, including when MongoDB is unreachable, so the
caller reads ``db: "error"`` from the payload instead of having to interpret a
transport failure. Only the payload changes.
"""

from typing import Literal, Protocol, cast

from fastapi import APIRouter
from pymongo.errors import PyMongoError

from app.api.deps import ContextDep
from app.broker.mt5_worker import Mt5Health
from app.db.models import ContractModel
from app.timeutil import now_utc, utc_to_epoch_ms

router = APIRouter(tags=["health"])


class _HealthReportingBroker(Protocol):
    """The slice of the broker surface that reports terminal session health.

    ``AppContext.broker`` is typed as the frozen ``BrokerClient`` protocol, which
    does not include ``health`` (it is a concrete ``Mt5Client`` extension), so the
    route narrows it here rather than widening the broker interface.
    """

    def health(self) -> Mt5Health: ...


class HealthResponse(ContractModel):
    """Liveness answer."""

    status: Literal["ok"] = "ok"


class ReadinessReport(ContractModel):
    """The machine-readable readiness summary (plan §13)."""

    db: Literal["ok", "error"]
    mt5: Literal["ok", "degraded", "error"]
    last_tick_age_ms: int | None
    ingestion_queue_depth: int
    bars_written: int


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """Liveness: the process is up and serving."""
    return HealthResponse()


@router.get("/health/ready", response_model=ReadinessReport)
async def readiness(ctx: ContextDep) -> ReadinessReport:
    """Readiness report: DB ping, MT5 session state, and ingestion counters.

    ``lastTickAgeMs`` is null until the first tick has been persisted, so a
    freshly started process is distinguishable from a stalled one.
    """
    db_status: Literal["ok", "error"] = "ok"
    try:
        await ctx.db.command("ping")
    except PyMongoError:
        db_status = "error"

    mt5_status: Literal["ok", "degraded", "error"] = "error"
    try:
        session = cast(_HealthReportingBroker, ctx.broker).health()
    except Exception:
        mt5_status = "error"
    else:
        if session.connected:
            mt5_status = "ok"
        elif session.reconnecting:
            mt5_status = "degraded"

    stats = ctx.ingestion.stats()
    last_tick_age_ms = (
        None
        if stats.last_tick_epoch_ms is None
        else utc_to_epoch_ms(now_utc()) - stats.last_tick_epoch_ms
    )
    return ReadinessReport(
        db=db_status,
        mt5=mt5_status,
        last_tick_age_ms=last_tick_age_ms,
        ingestion_queue_depth=stats.queue_depth,
        bars_written=stats.bars_written,
    )


__all__ = ["HealthResponse", "ReadinessReport", "router"]
