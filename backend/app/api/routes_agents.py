# ruff: noqa: N815 - field names are camelCase to match the frontend contract
"""Agent-run routes: trigger, history, detail, latest prediction (plan §10).

Thin over :func:`app.services.pipeline.run_pipeline_for_setup` and
:class:`app.agents.repository.AgentRunsRepository`. Auth-gated like every
other ``/api`` router; errors use the shared JSON envelope (busy → 409,
unknown id → 404, no detector flag → 422, provider/DB failure → 503).

The trigger entry obeys the plan §2 pipeline-entry rule: only Phase 3
detector output (recomputed over stored bars, latest accept wins) may start
a run. There is no manual "force trade" path — an explicit ``setupId`` is
validated against the recomputed flag and rejected as stale on mismatch.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from pymongo.errors import PyMongoError

from app.agents.repository import AgentRunsRepository, to_contract_run
from app.agents.state import BarBundle, SetupBundle
from app.api.deps import ContextDep, require_auth
from app.api.errors import BrokerApiError, ConflictError, NotFoundError, ValidationApiError
from app.broker.base import Bar, BrokerError
from app.db.repositories import OhlcRepository
from app.forecast.repository import ForecastRepository
from app.logging_setup import log_extra
from app.services.pipeline import (
    PipelineBusyError,
    run_pipeline_for_setup,
    try_reserve_run_slot,
)
from app.strategy import detector
from app.strategy.detector import DetectorResult
from app.timeutil import now_utc, utc_to_epoch_ms

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["agent-runs"], dependencies=[Depends(require_auth)])

DEFAULT_HISTORY_LIMIT = 50
MAX_HISTORY_LIMIT = 200
OUTCOMES = ("trade", "pass", "veto")

# Detector scan budget for the trigger: H4/H1 context plus the M15 lookback
# (in closes) over which the latest accept wins.
CTX_H4_BARS = 80
CTX_H1_BARS = 100
CTX_M15_BARS = 220
SCAN_M15_CLOSES = 96


class TriggerBody(BaseModel):
    """``POST /api/agent-runs/run`` body: optional setup identity to confirm."""

    setupId: str | None = None


def _setup_identity(timeframe: str, trigger_time_ms: int) -> str:
    """Stable setup identity (detector setups carry no id of their own)."""
    return f"{timeframe}@{trigger_time_ms}"


def _to_bundle(result: DetectorResult, m15: list[Bar]) -> SetupBundle:
    """Map an accepted detector flag to the pipeline's frozen setup bundle."""
    setup = result.setup
    assert setup is not None
    # A present setup implies a directional bias (neutral returns no setup).
    assert setup.bias in ("long", "short"), f"unexpected detector bias {setup.bias!r}"
    bias: Literal["bullish", "bearish"] = "bullish" if setup.bias == "long" else "bearish"
    trigger_time_ms = m15[-1].time * 1000
    reasons = ",".join(setup.reasons)
    return SetupBundle(
        description=f"detector flag: {setup.direction} @ {setup.trigger_price} [{reasons}]",
        timeframe="M15",
        bias=bias,
        direction=setup.direction,
        trigger_price=setup.trigger_price,
        atr=setup.atr_at_trigger,
        trigger_time_ms=trigger_time_ms,
        reason_codes=tuple(setup.reasons),
    )


async def _resolve_setup(
    ohlc: OhlcRepository, gold: str
) -> tuple[SetupBundle, BarBundle] | None:
    """Re-run the Phase 3 detector over stored bars; latest accept wins.

    H4/H1 context is cut at each candidate trigger bar (no lookahead). None
    when no window in the scan budget accepts.
    """
    started = time.perf_counter()
    h4 = await ohlc.get_latest(gold, "H4", CTX_H4_BARS)
    h1 = await ohlc.get_latest(gold, "H1", CTX_H1_BARS)
    m15 = await ohlc.get_latest(gold, "M15", CTX_M15_BARS)
    if not m15:
        return None
    first = max(len(m15) - SCAN_M15_CLOSES, 1)
    for end in range(len(m15), first - 1, -1):
        window = m15[:end]
        bar_time = window[-1].time
        h4w = [bar for bar in h4 if bar.time <= bar_time]
        h1w = [bar for bar in h1 if bar.time <= bar_time]
        result = detector.evaluate(h4w, h1w, window)
        if result.setup is not None:
            bundle = _to_bundle(result, window)
            logger.debug(
                "agent trigger setup scan",
                extra=log_extra(
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    trigger_time_ms=bundle.trigger_time_ms,
                ),
            )
            return bundle, BarBundle(h4=tuple(h4w), h1=tuple(h1w), m15=tuple(window))
    logger.debug(
        "agent trigger setup scan (no setup)",
        extra=log_extra(latency_ms=(time.perf_counter() - started) * 1000.0),
    )
    return None


def _normalize_totals(raw: Any) -> dict[str, Any] | None:
    """Return totals with both cost estimates (additive, backward compat).

    Non-dict payloads map to ``None``: a corrupt totals value must not leak
    a raw scalar into the contract ``AgentRun`` shape.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        return None
    out = dict(raw)
    out.setdefault("cost_usd_actual", None)
    out.setdefault("cost_source", "missing")
    return out


def _detail_view(document: dict[str, Any]) -> dict[str, Any]:
    """Contract ``AgentRun`` plus the audit extras (forecast ref, provenance)."""
    view = to_contract_run(document)
    view["reason"] = document.get("reason")
    view["forecastRef"] = document.get("forecastRef")
    view["provenance"] = document.get("provenance")
    view["totals"] = _normalize_totals(document.get("totals"))
    setup = document.get("setup", {})
    if isinstance(setup, dict):
        view["setupFull"] = setup
    return view


@router.post("/agent-runs/run", status_code=202)
async def trigger_agent_run(body: TriggerBody, ctx: ContextDep) -> JSONResponse:
    """Trigger the pipeline on the latest detector flag; return 202 + poll (I7).

    Runs take 30–90 s (``GRAPH_TIMEOUT_S=300`` budget), well past typical
    HTTP client/proxy timeouts — so the run executes in a background task and
    the client polls ``GET /api/agent-runs/{runId}`` until it flips from 404
    (pending) to 200 (persisted transcript). The single-flight slot is
    reserved synchronously before the task spawns, so overlaps still fail
    fast with 409 and a disconnect never cancels the run (the marker is
    released by the pipeline's ``finally``). 422 when stored bars hold no
    setup or the given ``setupId`` no longer matches the latest flag.
    """
    gold = ctx.settings.mt5_symbol_gold
    try:
        resolved = await _resolve_setup(ctx.ohlc, gold)
    except PyMongoError as exc:
        raise BrokerApiError(f"history store unavailable: {exc}") from exc
    if resolved is None:
        raise ValidationApiError("no detector setup in stored bars (NO_SETUP)")
    setup, bars = resolved
    if body.setupId is not None and body.setupId != _setup_identity(
        setup.timeframe, setup.trigger_time_ms
    ):
        raise ValidationApiError(f"stale setupId {body.setupId!r} (STALE_SETUP)")
    try:
        account = await ctx.broker.account_info()
    except BrokerError as exc:
        raise BrokerApiError(f"account snapshot unavailable: {exc}") from exc
    try:
        spec = await ctx.broker.symbol_info(gold)
    except BrokerError as exc:
        raise BrokerApiError(f"symbol spec unavailable: {exc}") from exc
    run_id = uuid4().hex
    try:
        reserved = await try_reserve_run_slot(
            run_id, ctx.runtime, utc_to_epoch_ms(now_utc())
        )
    except PyMongoError as exc:
        raise BrokerApiError(f"agent store unavailable: {exc}") from exc
    if not reserved:
        raise ConflictError(f"pipeline busy: skipping setup {_setup_identity(
            setup.timeframe, setup.trigger_time_ms)}")

    async def _background() -> None:
        try:
            await run_pipeline_for_setup(
                setup,
                bars,
                reason="api-trigger",
                db=ctx.db,
                ohlc=ctx.ohlc,
                equity=account.equity,
                spec=spec,
                config_service=ctx.config,
                runtime=ctx.runtime,
                settings=ctx.settings,
                run_id=run_id,
                slot_reserved=True,
            )
        except PipelineBusyError as exc:
            # Lost a sub-ms reservation race; the slot stays reserved for the
            # winner, so this run never existed — log only, never persist.
            logger.warning(
                "agent background run lost reservation race",
                extra=log_extra(run_id=run_id, error=str(exc)),
            )
        except ValueError as exc:
            # S4: invalid inputs surface here (background) — log with a clear
            # marker since there is no request left to answer 422 to.
            logger.warning(
                "agent background run invalid inputs",
                extra=log_extra(run_id=run_id, error=str(exc)),
            )
        except Exception:
            logger.exception("agent background run failed", extra=log_extra(run_id=run_id))

    task = asyncio.create_task(_background())

    def _log_task_done(done: asyncio.Task[None]) -> None:
        try:
            done.result()
        except Exception:
            logger.exception(
                "agent background task crashed", extra=log_extra(run_id=run_id)
            )

    task.add_done_callback(_log_task_done)
    return JSONResponse(
        status_code=202,
        content={"runId": run_id, "status": "pending"},
        headers={"Retry-After": "5"},
    )


@router.get("/agent-runs")
async def list_agent_runs(
    ctx: ContextDep,
    outcome: str | None = Query(default=None),
    from_ms: int | None = Query(default=None, alias="from"),
    to_ms: int | None = Query(default=None, alias="to"),
    limit: int = Query(default=DEFAULT_HISTORY_LIMIT, ge=1, le=MAX_HISTORY_LIMIT),
) -> list[dict[str, Any]]:
    """Newest-first run summaries with the contract ``AgentRunFilter`` fields."""
    if outcome is not None and outcome not in OUTCOMES:
        raise ValidationApiError(f"outcome must be one of {OUTCOMES}")
    repo = AgentRunsRepository(ctx.db)
    try:
        runs = await repo.list_runs(outcome=outcome, from_ms=from_ms, to_ms=to_ms, limit=limit)
    except PyMongoError as exc:
        raise BrokerApiError(f"agent store unavailable: {exc}") from exc
    try:
        from app.db.collections import AGENT_LOGS

        run_ids = [run.get("id") for run in runs if isinstance(run, dict) and run.get("id")]
        if run_ids:
            cursor = ctx.db[AGENT_LOGS].find(
                {"runId": {"$in": run_ids}}, {"runId": 1, "totals": 1}
            )
            documents = await cursor.to_list(length=len(run_ids))
            totals_by_id = {
                doc.get("runId"): doc.get("totals")
                for doc in documents
                if isinstance(doc, dict)
            }
            for run in runs:
                raw_totals = totals_by_id.get(run.get("id"))
                if isinstance(raw_totals, dict):
                    run["totals"] = _normalize_totals(raw_totals)
    except PyMongoError as exc:
        raise BrokerApiError(f"agent store unavailable: {exc}") from exc
    except Exception:  # noqa: BLE001 - totals enrichment is additive only
        logger.warning("agent-runs list totals enrichment skipped", exc_info=True)
    return runs


@router.get("/agent-runs/{run_id}")
async def get_agent_run(run_id: str, ctx: ContextDep) -> dict[str, Any]:
    """Full run: contract fields plus setup bundle, forecast ref, provenance."""
    repo = AgentRunsRepository(ctx.db)
    try:
        document = await repo.get_document(run_id)
    except PyMongoError as exc:
        raise BrokerApiError(f"agent store unavailable: {exc}") from exc
    if document is None:
        raise NotFoundError(f"unknown agent run {run_id!r}")
    return _detail_view(document)


@router.get("/predictions/latest")
async def get_latest_prediction(ctx: ContextDep) -> dict[str, Any]:
    """Latest ``predictions`` document for operator inspection (diagnostic).

    NOTE (minor 8): ``timestamp`` here is bar-time **seconds** (the forecast
    window's ``maxBarTime``), while ``agent_logs.triggeredAt`` is Unix **ms**
    — do not join the two without converting units.
    """
    repo = ForecastRepository(ctx.db)
    try:
        documents = await repo.get_latest(1)
    except PyMongoError as exc:
        raise BrokerApiError(f"prediction store unavailable: {exc}") from exc
    if not documents:
        raise NotFoundError("no predictions stored yet")
    document = dict(documents[0])
    raw_id = document.pop("_id", None)
    return {"id": str(raw_id), **document}


__all__ = ["router"]
