"""Phase 4 pipeline runner service (plan §9).

``run_pipeline_for_setup()`` owns one end-to-end run over a frozen detector
setup: single-flight guard → freeze inputs (TimesFM forecast persisted to
``predictions``, calendar snapshot, headlines) → LangGraph pipeline → cost
rollup → transcript persisted to ``agent_logs`` → caller summary.

Failure discipline (§8.4): every fault maps to ``pass`` (abstain) or ``veto``
(blocked) — never to an un-gated trade. The transcript is persisted even on
failure. No MT5 writes, no position changes, no broadcaster emissions here;
the runner returns data and Phase 5 decides what to execute.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

import httpx
from pymongo.errors import BulkWriteError, DuplicateKeyError

from app.agents.forecast_node import ForecastNodeConfig
from app.agents.graph import GraphDeps, PipelineRunResult
from app.agents.graph import run_pipeline as run_graph
from app.agents.macro import MacroConfig
from app.agents.repository import AgentRunsRepository, RunProvenance, StoredRun
from app.agents.risk_node import RiskInputs
from app.agents.state import BarBundle, LLMClient, RunTotals, SetupBundle, StepRecord
from app.agents.trader import TraderConfig
from app.broker.base import SymbolSpec
from app.db.models import DEFAULT_RISK_CONFIG
from app.db.repositories import ConfigRepository, OhlcRepository
from app.forecast.interface import Forecaster, ForecastError, ForecastResult
from app.forecast.repository import ForecastRepository
from app.forecast.timesfm_service import get_singleton as get_forecaster
from app.forecast.windows import ForecastConfig, OhlcReader, build_forecast_window
from app.llm.client import OpenRouterClient
from app.llm.config import AgentLLMConfig
from app.llm.tools import CalcToolExecutor
from app.logging_setup import log_extra
from app.news.cache import NewsCache, NewsResult
from app.news.calendar import (
    CalendarConfig,
    CalendarFetchError,
    CalendarParseError,
    fetch_calendar_payload,
    parse_calendar_payload,
    should_refresh,
)
from app.news.exa_tools import ExaMCPToolExecutor, ExaToolConfig
from app.news.windows import CalendarSnapshot, WindowsConfig, evaluate_calendar
from app.risk import engine as risk_engine
from app.services.config_service import ConfigService
from app.services.runtime_state import RuntimeStateService
from app.strategy.params import StrategyParams
from app.timeutil import now_utc, utc_to_epoch_ms

if TYPE_CHECKING:
    from app.settings import Settings

logger = logging.getLogger(__name__)

#: A marker older than this is treated as orphaned (restart crash) and
#: reclaimed with a warning instead of blocking the pipeline forever.
MARKER_STALE_AFTER_MS = 900_000

#: Whole-graph wall-clock budget; LLM runs take 30–90s (plan §2).
GRAPH_TIMEOUT_S = 300.0

#: P1-2: how many recent successful forecasts form the band-width percentile
#: baseline ("...of your last 200 forecasts").
BAND_WIDTH_HISTORY_LIMIT = 200


class PipelineBusyError(Exception):
    """A run is already active; the new trigger was skipped (maps to HTTP 409)."""

    def __init__(self, setup_id: str) -> None:
        super().__init__(f"pipeline busy: skipping setup {setup_id}")
        self.setup_id = setup_id


@dataclass(frozen=True, slots=True)
class PipelineSummary:
    """Caller-facing outcome of one pipeline run (plan §9, step 6)."""

    run_id: str
    triggered_at_ms: int
    outcome: Literal["trade", "pass", "veto"]
    reason: str | None
    proposal: dict[str, Any] | None
    violation: dict[str, Any] | None
    cost_usd: float
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    forecast_degraded: bool
    calendar_stale: bool
    news_degraded: bool
    steps: tuple[StepRecord, ...] = ()
    # Wave 6 (plan §5 B3): Exa tool usage read off the macro step extras
    # after the graph completes. Defaulted so old readers/constructors
    # (incl. _backstop) keep working unchanged.
    exa_tools_used: bool = False
    exa_tool_calls: int = 0
    #: Strategy method that produced the run (P2-1). The graph result carries
    #: no method field, so the entrypoint stamps it onto the summary + stored
    #: provenance after the run returns (and threads it into ``GraphDeps`` so
    #: ``fixed_fusion`` applies its deterministic fusion node).
    method: str = "multi_agent"


_Flight: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None


def _flight_lock() -> asyncio.Lock:
    """Return the process-wide single-flight lock, rebound when the loop changes.

    Rebinding matters for tests: pytest-asyncio gives each test a fresh event
    loop, and a lock bound to a closed loop would fail on acquire.
    """
    global _Flight
    loop = asyncio.get_running_loop()
    if _Flight is None or _Flight[0] is not loop or _Flight[0].is_closed():
        _Flight = (loop, asyncio.Lock())
    return _Flight[1]


#: I1: synchronous in-process single-flight flag. ``asyncio`` runs one
#: coroutine at a time between awaits, so a sync check-and-set here is atomic
#: — unlike ``lock.locked()`` + ``async with lock``, which leaves a TOCTOU
#: window where a second trigger parks behind the first instead of 409ing.
#: The flag is set before the first await and cleared in ``finally``.
_IN_FLIGHT = False


def _try_claim_flight() -> bool:
    """Atomically claim the in-process slot; False when a run is active."""
    global _IN_FLIGHT
    if _IN_FLIGHT or (_Flight is not None and _Flight[1].locked()):
        return False
    _IN_FLIGHT = True
    return True


def _release_flight() -> None:
    """Release the in-process slot claimed by :func:`_try_claim_flight`."""
    global _IN_FLIGHT
    _IN_FLIGHT = False


def is_pipeline_busy() -> bool:
    """Best-effort synchronous busy peek (no claiming, for 202 pre-checks)."""
    return _IN_FLIGHT or (_Flight is not None and _Flight[1].locked())


async def try_reserve_run_slot(
    run_id: str, runtime: RuntimeStateService | None, now_ms: int
) -> bool:
    """Atomically reserve the single-flight slot for ``run_id`` (I7).

    The in-process flag is claimed synchronously (no TOCTOU), then the
    cross-process Mongo marker. Returns False when another run holds either
    — the caller must answer 409, never queue. A successful reservation is
    released by :func:`run_pipeline_for_setup` (pass ``slot_reserved=True``).
    """
    if not _try_claim_flight():
        return False
    if runtime is not None:
        claimed = await runtime.claim_pipeline_run(
            run_id, now_ms=now_ms, stale_after_ms=MARKER_STALE_AFTER_MS
        )
        if not claimed:
            _release_flight()
            return False
    return True


def resolve_phase4_configs(
    settings: Settings,
) -> tuple[AgentLLMConfig, ForecastConfig, CalendarConfig, WindowsConfig]:
    """Build every Phase 4 config from ``Settings`` (single source of truth, I4).

    ``from_env()`` stays as the test fallback; production (routes/script)
    passes ``ctx.settings`` so DB-writable ``Settings`` values actually reach
    the pipeline instead of being shadowed by process env.
    """
    return (
        AgentLLMConfig.from_settings(settings),
        ForecastConfig.from_settings(settings),
        CalendarConfig.from_settings(settings),
        WindowsConfig.from_settings(settings),
    )


def resolve_phase4_configs_with_exa(
    settings: Settings,
) -> tuple[
    AgentLLMConfig,
    ForecastConfig,
    CalendarConfig,
    WindowsConfig,
    ExaToolConfig,
]:
    """Build every Phase 4 config plus the Exa tool config (Wave 6, plan §5 B3).

    Kept separate from :func:`resolve_phase4_configs` (which stays a 4-tuple)
    so existing unpacking callers outside this module keep working.
    """
    llm_cfg, fc_cfg, cal_cfg, win_cfg = resolve_phase4_configs(settings)
    return (llm_cfg, fc_cfg, cal_cfg, win_cfg, ExaToolConfig.from_settings(settings))


def _exa_usage_from_steps(steps: list[StepRecord] | tuple[StepRecord, ...]) -> tuple[bool, int]:
    """Read Exa tool usage off the macro step extras (plan §5 B3).

    ``run_macro`` records ``tools_used: bool`` and ``tool_calls: list`` in
    ``StepRecord.output`` when the tool loop ran; the legacy ``chat_json``
    path records neither. Missing keys mean "no tools" — never raise here.
    """
    for step in steps:
        if step.agent != "macro" or not isinstance(step.output, dict):
            continue
        tools_used = bool(step.output.get("tools_used", False))
        tool_calls = step.output.get("tool_calls", [])
        count = len(tool_calls) if isinstance(tool_calls, (list, tuple)) else 0
        return tools_used, count
    return False, 0


def default_trader_config() -> TraderConfig:
    """Fallback trader math bound to the versioned detector constants (I2).

    Gives :func:`TraderConfig.from_strategy_params` its production caller so
    the ATR constants cannot drift from what the detector/backtest used.
    Explicit ``TRADER_*`` env overrides win when set; otherwise the
    versioned ``StrategyParams`` defaults apply. The live ``RiskConfig``
    overrides this per-run (see ``_run_once``).
    """
    env = TraderConfig.from_env()
    if env != TraderConfig():
        return env
    return TraderConfig.from_strategy_params(StrategyParams())


def _setup_id(setup: SetupBundle) -> str:
    """Human-readable setup identity for skip logs (detector setups have no id)."""
    return f"{setup.timeframe}@{setup.trigger_time_ms}"


async def _with_band_width_history(db: Any, result: ForecastResult) -> ForecastResult:
    """Attach the model's recent terminal band widths to ``result`` (P1-2).

    Reads the last ``BAND_WIDTH_HISTORY_LIMIT`` successful ``predictions`` docs
    via :class:`ForecastRepository` and stamps their terminal band widths onto
    ``result.band_width_history`` so :func:`run_forecast` can compute the
    uncertainty percentile. Every failure (no db, read error, malformed doc)
    degrades to an empty history — ``run_forecast`` then keeps the LLM value.
    This must never fail a run.
    """
    if db is None:
        return result
    try:
        repo = ForecastRepository(db)
        history = await repo.recent_band_width_history(BAND_WIDTH_HISTORY_LIMIT)
    except Exception as exc:  # noqa: BLE001 - history is advisory, never fatal
        logger.warning(
            "pipeline: band-width history read failed",
            extra=log_extra(error=str(exc)),
        )
        return result
    if not history:
        return result
    return replace(result, band_width_history=history)


def _forecast_failure(config: ForecastConfig, error_code: str) -> ForecastResult:
    """Named forecast failure when no window could be built (plan §5.3)."""
    return ForecastResult(
        success=False,
        model_id=config.model_id,
        timeframe=config.timeframe,
        symbol_gold=config.gold_symbol,
        symbol_dxy=config.dxy_symbol,
        context_bars=config.context_bars,
        horizon_bars=config.horizon_bars,
        quantile_levels=config.quantile_levels,
        error_code=error_code,
    )


async def _load_calendar_snapshot(
    db: Any,
    calendar_config: CalendarConfig,
    windows_config: WindowsConfig,
    now: datetime,
) -> CalendarSnapshot:
    """Fetch-or-last-good calendar snapshot; never raises (fail-closed, §6.1)."""
    if db is None:
        return evaluate_calendar((), as_of=None, now=now)
    cache = NewsCache(db)
    try:
        record = await cache.load_calendar()
    except Exception as exc:  # noqa: BLE001 - cache must never fail a run
        logger.warning("pipeline: calendar cache read failed", extra=log_extra(error=str(exc)))
        record = None
    last_fetch = record.fetched_at if record is not None else None
    if should_refresh(last_fetch, now, refresh_hours=calendar_config.refresh_hours):
        try:
            async with httpx.AsyncClient() as client:
                payload = await fetch_calendar_payload(client, calendar_config.feed_url)
            parsed = parse_calendar_payload(payload)
            await cache.save_calendar(
                [dict(row) for row in payload] if isinstance(payload, list) else [],
                now=now,
            )
            return evaluate_calendar(
                parsed.events,
                as_of=now,
                now=now,
                max_age_hours=calendar_config.max_age_hours,
                before_minutes=windows_config.block_minutes_before,
                after_minutes=windows_config.block_minutes_after,
            )
        except (CalendarFetchError, CalendarParseError, httpx.HTTPError, OSError) as exc:
            logger.warning(
                "pipeline: calendar fetch failed, using last-good",
                extra=log_extra(error=str(exc)),
            )
    events: tuple[Any, ...] = ()
    if record is not None:
        try:
            events = parse_calendar_payload(record.payload).events
        except CalendarParseError as exc:
            logger.warning("pipeline: cached calendar unparsable", extra=log_extra(error=str(exc)))
            events = ()
    return evaluate_calendar(
        events,
        as_of=last_fetch,
        now=now,
        max_age_hours=calendar_config.max_age_hours,
        before_minutes=windows_config.block_minutes_before,
        after_minutes=windows_config.block_minutes_after,
    )


async def _load_news(db: Any, now: datetime) -> NewsResult:
    """Empty, non-degraded headline result for the no-caller-news path.

    News now arrives through the macro agent's Exa tool loop, which fetches and
    caches headlines inside the graph, so the pipeline no longer prefetches
    them. An empty headline set here is a legitimate state (the macro node
    renders it as "proceed without them"), not a permanent failure — the old
    ``currents-removed`` degraded flag was hardcoded-on every run and cried
    wolf. Only a genuine source outage should set ``degraded``; that signal
    lives on the macro step (``output.exa_degraded``), not on this stub.
    """
    return NewsResult(
        headlines=(),
        degraded=False,
        degraded_reason=None,
        from_cache=False,
        as_of=None,
    )


async def _build_risk_inputs(
    snapshot: CalendarSnapshot,
    *,
    risk_inputs: RiskInputs | None,
    equity: float | None,
    spec: SymbolSpec | None,
    config_service: ConfigService | None,
    runtime: RuntimeStateService | None,
    db: Any,
    now: datetime,
) -> RiskInputs:
    """Use injected inputs, else freeze engine inputs from live state (plan §9.2)."""
    if risk_inputs is not None:
        return risk_inputs
    if equity is None or spec is None:
        raise ValueError("risk_inputs or (equity + spec) is required")
    if config_service is not None:
        risk_config = await config_service.get()
    elif db is not None:
        risk_config = await ConfigRepository(db).get_current() or DEFAULT_RISK_CONFIG
    else:
        risk_config = DEFAULT_RISK_CONFIG
    paused = False
    day_baseline: float | None = None
    peak_equity: float | None = None
    cooldown_until: datetime | None = None
    if runtime is not None:
        state = await runtime.snapshot()
        paused = state.systemState == "paused"
        day_baseline = state.dayBaseline
        # Resolve the drawdown state (expire-then-reset) before freezing inputs,
        # exactly as ``observe_equity`` and the backtest do: a passed cooldown
        # resets the stale peak to the current equity so a strategy run that
        # lands between cooldown expiry and the next equity observation cannot
        # emit a spurious fresh-trip veto (and re-arm) against a stale peak.
        resolved_peak, resolved_until = risk_engine.resolve_drawdown_state(
            now,
            float(equity),
            state.peakEquity,
            runtime.drawdown_cooldown_until,
        )
        peak_equity = resolved_peak if resolved_peak > 0 else None
        cooldown_until = resolved_until
    return RiskInputs(
        equity=equity,
        spec=spec,
        now=now,
        config=risk_config,
        blocked_windows=snapshot.windows,
        paused=paused,
        day_baseline=day_baseline,
        peak_equity=peak_equity,
        drawdown_cooldown_until=cooldown_until,
    )


def _tool_call_count(step: StepRecord) -> int:
    """Count tool calls recorded in a step output (0 when absent)."""
    output = step.output if isinstance(step.output, dict) else {}
    tool_calls = output.get("tool_calls")
    if isinstance(tool_calls, (list, tuple)):
        return len(tool_calls)
    return 0


async def _persist_llm_usage(db: Any, *, result: PipelineRunResult) -> None:
    """Write one ``llm_usage`` doc per step; never fails the run.

    Skipped when ``db`` is None or there are no steps (incl. the backstop
    and llm-unavailable paths, which carry zero tokens). Failures log a
    warning only — the ``agent_logs`` transcript is already persisted.

    Per-step audit shape: ``generationId`` is the step's LAST tool-loop
    round id (``None`` for single-shot calls without an id and for the
    local risk gate); ``toolCallCount`` counts the ``tool_calls`` entries
    recorded in the step output (0 when the step ran single-shot).
    Idempotent: the ``(runId, agent, timestamp)`` unique index turns a
    retried persist into a duplicate-key no-op (logged info, not a failure).
    """
    if db is None or not result.steps:
        return
    try:
        from app.db.models import LlmUsageDoc
        from app.db.repositories import LlmUsageRepository

        docs: list[LlmUsageDoc] = []
        for step in result.steps:
            cost_source = getattr(step, "cost_source", "missing")
            if cost_source != "gateway":
                cost_source = "missing"
            docs.append(
                LlmUsageDoc(
                    runId=result.run_id,
                    agent=step.agent,
                    model=step.model,
                    promptVersion=step.prompt_version,
                    promptTokens=step.prompt_tokens,
                    completionTokens=step.completion_tokens,
                    totalTokens=step.prompt_tokens + step.completion_tokens,
                    costUsd=getattr(step, "cost_usd_actual", None),
                    costSource=cost_source,  # type: ignore[arg-type]
                    generationId=getattr(step, "generation_id", None),
                    latencyMs=step.latency_ms,
                    timestamp=step.timestamp_ms,
                    outcome=result.outcome,
                    errorCode=step.error_code,
                    toolCallCount=_tool_call_count(step),
                )
            )
        await LlmUsageRepository(db).insert_many(docs)
    except DuplicateKeyError:
        # Retry of an already-persisted run (unique runId/agent/timestamp
        # index): the audit rows exist, nothing left to do.
        logger.info(
            "pipeline: llm usage already persisted",
            extra=log_extra(run_id=result.run_id),
        )
    except BulkWriteError as exc:
        details = exc.details or {}
        write_errors = details.get("writeErrors", [])
        if write_errors and all(
            isinstance(error, dict) and error.get("code") == 11000 for error in write_errors
        ):
            logger.info(
                "pipeline: llm usage already persisted",
                extra=log_extra(run_id=result.run_id),
            )
        else:
            logger.warning(
                "pipeline: llm usage persist failed",
                extra=log_extra(run_id=result.run_id, error=str(exc)),
            )
    except Exception as exc:  # noqa: BLE001 - usage audit must never fail a run
        logger.warning(
            "pipeline: llm usage persist failed",
            extra=log_extra(run_id=result.run_id, error=str(exc)),
        )


async def _persist_run(
    db: Any,
    *,
    result: PipelineRunResult,
    setup: SetupBundle,
    provenance: RunProvenance,
) -> None:
    """Persist the full transcript to ``agent_logs`` (plan §8.5, §9.6)."""
    repo = AgentRunsRepository(db)
    totals: dict[str, Any] = {
        "latency_ms": result.totals.latency_ms,
        "prompt_tokens": result.totals.prompt_tokens,
        "completion_tokens": result.totals.completion_tokens,
        "cost_usd": result.totals.cost_usd,
        "cost_usd_actual": result.totals.cost_usd_actual,
        "cost_source": result.totals.cost_source,
    }
    await repo.save_run(
        StoredRun(
            run_id=result.run_id,
            triggered_at_ms=result.triggered_at_ms,
            setup=setup,
            steps=tuple(result.steps),
            provenance=provenance,
            outcome=result.outcome,
            reason=result.reason,
            proposal=result.proposal,
            violation=result.violation,
            totals=totals,
        )
    )
    await _persist_llm_usage(db, result=result)


def _summarize(
    result: PipelineRunResult,
    provenance: RunProvenance,
    wall_latency_ms: float,
) -> PipelineSummary:
    """Map the graph result to the caller-facing summary."""
    exa_tools_used, exa_tool_calls = _exa_usage_from_steps(result.steps)
    return PipelineSummary(
        run_id=result.run_id,
        triggered_at_ms=result.triggered_at_ms,
        outcome=result.outcome,
        reason=result.reason,
        proposal=result.proposal,
        violation=result.violation,
        cost_usd=result.totals.cost_usd,
        latency_ms=wall_latency_ms,
        prompt_tokens=result.totals.prompt_tokens,
        completion_tokens=result.totals.completion_tokens,
        forecast_degraded=result.forecast_degraded,
        calendar_stale=result.calendar_stale,
        news_degraded=result.news_degraded,
        steps=tuple(result.steps),
        exa_tools_used=exa_tools_used,
        exa_tool_calls=exa_tool_calls,
        method=provenance.method,
    )


async def run_pipeline_for_setup(
    setup: SetupBundle,
    bars: BarBundle,
    *,
    reason: str = "manual",
    db: Any = None,
    llm: LLMClient | None = None,
    llm_config: AgentLLMConfig | None = None,
    forecaster: Forecaster | None = None,
    forecast_config: ForecastConfig | None = None,
    ohlc: OhlcReader | None = None,
    forecast: ForecastResult | None = None,
    calendar_snapshot: CalendarSnapshot | None = None,
    calendar_config: CalendarConfig | None = None,
    windows_config: WindowsConfig | None = None,
    news: NewsResult | None = None,
    trader_config: TraderConfig | None = None,
    macro_config: MacroConfig | None = None,
    forecast_node_config: ForecastNodeConfig | None = None,
    risk_inputs: RiskInputs | None = None,
    equity: float | None = None,
    spec: SymbolSpec | None = None,
    config_service: ConfigService | None = None,
    runtime: RuntimeStateService | None = None,
    settings: Settings | None = None,
    run_id: str | None = None,
    slot_reserved: bool = False,
    graph_timeout_s: float = GRAPH_TIMEOUT_S,
    method: str = "multi_agent",
) -> PipelineSummary:
    """Run the full Phase 4 pipeline for one frozen detector setup.

    Callable with only ``(setup, bars)`` — every other dependency defaults
    from ``settings`` (preferred) or env/test fallbacks, so routes and scripts
    share one entry point. Tests inject ``llm`` (``FakeLLM``), ``forecast``,
    ``calendar_snapshot``, ``news``, and ``risk_inputs`` for zero-network runs.

    ``method`` (P2-1/P2-2) is the resolved strategy method for this run; it is
    threaded into ``GraphDeps`` (so ``fixed_fusion`` applies its deterministic
    fusion node) and stamped onto the summary and stored provenance.

    Raises :class:`PipelineBusyError` when a run is already active (the
    trigger is skipped and logged, never queued). Raises :class:`ValueError`
    for missing risk inputs before the guard is touched. Every other failure
    maps to a persisted ``pass`` — never to an un-gated trade.
    """
    resolved_run_id = run_id if run_id is not None else uuid4().hex
    now = now_utc()
    triggered_at_ms = utc_to_epoch_ms(now)
    setup_id = _setup_id(setup)
    if settings is not None:
        resolved = resolve_phase4_configs_with_exa(settings)
        resolved_llm_config = llm_config if llm_config is not None else resolved[0]
        resolved_forecast_config = forecast_config if forecast_config is not None else resolved[1]
        resolved_calendar_config = calendar_config if calendar_config is not None else resolved[2]
        resolved_windows_config = windows_config if windows_config is not None else resolved[3]
        resolved_exa_config: ExaToolConfig | None = resolved[4]
        # I4: PIPELINE_MAX_CONCURRENT is the documented single-flight cap —
        # v1 supports exactly 1; anything else is a config error or a
        # deliberate future extension point, never silent.
        max_concurrent = settings.pipeline_max_concurrent
        if max_concurrent < 1:
            raise ValueError(f"pipeline_max_concurrent must be >= 1, got {max_concurrent}")
        if max_concurrent != 1:
            logger.warning(
                "pipeline: pipeline_max_concurrent != 1 is unsupported in v1; "
                "enforcing single-flight",
                extra=log_extra(max_concurrent=max_concurrent),
            )
    else:
        resolved_llm_config = llm_config if llm_config is not None else AgentLLMConfig.from_env()
        resolved_forecast_config = (
            forecast_config if forecast_config is not None else ForecastConfig()
        )
        resolved_calendar_config = (
            calendar_config if calendar_config is not None else CalendarConfig.from_env()
        )
        resolved_windows_config = (
            windows_config if windows_config is not None else WindowsConfig.from_env()
        )
        resolved_exa_config = ExaToolConfig.from_env()
    resolved_trader_config = trader_config  # bound to live risk config in _run_once
    # M2: operator tool-iteration budgets reach the agentic nodes via
    # GraphDeps (which already carries macro_config/forecast_config fields).
    # Explicit injection wins (tests); else Settings; else env defaults.
    # from_settings takes Settings|None and never raises (getattr guards).
    resolved_macro_config = (
        macro_config
        if macro_config is not None
        else (
            MacroConfig.from_settings(settings) if settings is not None else MacroConfig.from_env()
        )
    )
    resolved_forecast_node_config = (
        forecast_node_config
        if forecast_node_config is not None
        else (
            ForecastNodeConfig.from_settings(settings)
            if settings is not None
            else ForecastNodeConfig.from_env()
        )
    )
    if risk_inputs is None and equity is None and spec is None:
        # Fail fast with a clear error before touching the single-flight guard.
        # (Tests and scripts pass risk_inputs or equity+spec explicitly.)
        raise ValueError("risk_inputs or (equity + spec) is required")

    # I1: atomic in-process claim BEFORE any await — two coroutines cannot
    # both observe "free" here because there is no suspension point between
    # the check and the set. The 202 trigger path reserves via
    # try_reserve_run_slot() and passes slot_reserved=True to skip re-claiming.
    if not slot_reserved:
        if not _try_claim_flight():
            logger.warning(
                "pipeline busy; skipping setup",
                extra=log_extra(setup_id=setup_id, reason=reason),
            )
            raise PipelineBusyError(setup_id)
        claimed = True
        if runtime is not None:
            claimed = await runtime.claim_pipeline_run(
                resolved_run_id,
                now_ms=triggered_at_ms,
                stale_after_ms=MARKER_STALE_AFTER_MS,
            )
            if not claimed:
                _release_flight()
                logger.warning(
                    "pipeline marker held; skipping setup",
                    extra=log_extra(setup_id=setup_id, reason=reason),
                )
                raise PipelineBusyError(setup_id)
    lock = _flight_lock()
    async with lock:
        try:
            return await _run_guarded(
                setup,
                bars,
                run_id=resolved_run_id,
                triggered_at_ms=triggered_at_ms,
                reason=reason,
                db=db,
                llm=llm,
                llm_config=resolved_llm_config,
                forecaster=forecaster,
                forecast_config=resolved_forecast_config,
                ohlc=ohlc,
                forecast=forecast,
                calendar_snapshot=calendar_snapshot,
                calendar_config=resolved_calendar_config,
                windows_config=resolved_windows_config,
                news=news,
                exa_config=resolved_exa_config,
                trader_config=resolved_trader_config,
                macro_config=resolved_macro_config,
                forecast_node_config=resolved_forecast_node_config,
                risk_inputs=risk_inputs,
                equity=equity,
                spec=spec,
                config_service=config_service,
                runtime=runtime,
                graph_timeout_s=graph_timeout_s,
                method=method,
            )
        finally:
            _release_flight()
            if runtime is not None:
                await runtime.release_pipeline_run(resolved_run_id)


async def _run_guarded(
    setup: SetupBundle,
    bars: BarBundle,
    *,
    run_id: str,
    triggered_at_ms: int,
    reason: str,
    db: Any,
    llm: LLMClient | None,
    llm_config: AgentLLMConfig,
    forecaster: Forecaster | None,
    forecast_config: ForecastConfig,
    ohlc: OhlcReader | None,
    forecast: ForecastResult | None,
    calendar_snapshot: CalendarSnapshot | None,
    calendar_config: CalendarConfig,
    windows_config: WindowsConfig,
    news: NewsResult | None,
    trader_config: TraderConfig | None,
    risk_inputs: RiskInputs | None,
    equity: float | None,
    spec: SymbolSpec | None,
    config_service: ConfigService | None,
    runtime: RuntimeStateService | None,
    graph_timeout_s: float,
    exa_config: ExaToolConfig | None = None,
    macro_config: MacroConfig | None = None,
    forecast_node_config: ForecastNodeConfig | None = None,
    method: str = "multi_agent",
) -> PipelineSummary:
    """Guarded body: every unexpected failure still persists a ``pass``."""
    wall_started = time.perf_counter()
    try:
        return await _run_once(
            setup,
            bars,
            run_id=run_id,
            triggered_at_ms=triggered_at_ms,
            reason=reason,
            db=db,
            llm=llm,
            llm_config=llm_config,
            forecaster=forecaster,
            forecast_config=forecast_config,
            ohlc=ohlc,
            forecast=forecast,
            calendar_snapshot=calendar_snapshot,
            calendar_config=calendar_config,
            windows_config=windows_config,
            news=news,
            exa_config=exa_config,
            trader_config=trader_config,
            macro_config=macro_config,
            forecast_node_config=forecast_node_config,
            risk_inputs=risk_inputs,
            equity=equity,
            spec=spec,
            config_service=config_service,
            runtime=runtime,
            graph_timeout_s=graph_timeout_s,
            wall_started=wall_started,
            method=method,
        )
    except TimeoutError as exc:
        logger.warning("pipeline graph timed out", extra=log_extra(run_id=run_id, error=str(exc)))
        return await _backstop(
            db, setup, run_id, triggered_at_ms, "graph-timeout", wall_started, method
        )
    except Exception as exc:  # noqa: BLE001 - backstop: persist pass, never un-gated trade
        logger.exception("pipeline failed", extra=log_extra(run_id=run_id, error=str(exc)))
        return await _backstop(
            db,
            setup,
            run_id,
            triggered_at_ms,
            f"pipeline-error:{type(exc).__name__}",
            wall_started,
            method,
        )


async def _backstop(
    db: Any,
    setup: SetupBundle,
    run_id: str,
    triggered_at_ms: int,
    fail_reason: str,
    wall_started: float,
    method: str = "multi_agent",
) -> PipelineSummary:
    """Last-resort ``pass`` when even the guarded run raised (plan §8.4)."""
    if db is not None:
        try:
            await AgentRunsRepository(db).save_run(
                StoredRun(
                    run_id=run_id,
                    triggered_at_ms=triggered_at_ms,
                    setup=setup,
                    steps=(),
                    # Minor 2: the backstop fires when provenance was never
                    # measured — record all-degraded WITH the reason so the
                    # transcript is explicit, matching the returned summary.
                    provenance=RunProvenance(
                        forecast_degraded=True,
                        forecast_error=fail_reason,
                        calendar_stale=True,
                        calendar_reason=fail_reason,
                        news_degraded=True,
                        news_reason=fail_reason,
                        method=method,
                    ),
                    outcome="pass",
                    reason=fail_reason,
                )
            )
        except Exception as exc:  # noqa: BLE001 - persistence itself is down; log only
            logger.warning(
                "pipeline: backstop persist failed", extra=log_extra(run_id=run_id, error=str(exc))
            )
    wall_latency_ms = (time.perf_counter() - wall_started) * 1000.0
    logger.info(
        "pipeline run",
        extra=log_extra(run_id=run_id, outcome="pass", reason=fail_reason, cost_usd=0.0),
    )
    return PipelineSummary(
        run_id=run_id,
        triggered_at_ms=triggered_at_ms,
        outcome="pass",
        reason=fail_reason,
        proposal=None,
        violation=None,
        cost_usd=0.0,
        latency_ms=wall_latency_ms,
        prompt_tokens=0,
        completion_tokens=0,
        forecast_degraded=True,
        calendar_stale=True,
        news_degraded=True,
        method=method,
    )


async def _run_once(
    setup: SetupBundle,
    bars: BarBundle,
    *,
    run_id: str,
    triggered_at_ms: int,
    reason: str,
    db: Any,
    llm: LLMClient | None,
    llm_config: AgentLLMConfig,
    forecaster: Forecaster | None,
    forecast_config: ForecastConfig,
    ohlc: OhlcReader | None,
    forecast: ForecastResult | None,
    calendar_snapshot: CalendarSnapshot | None,
    calendar_config: CalendarConfig,
    windows_config: WindowsConfig,
    news: NewsResult | None,
    trader_config: TraderConfig | None,
    risk_inputs: RiskInputs | None,
    equity: float | None,
    spec: SymbolSpec | None,
    config_service: ConfigService | None,
    runtime: RuntimeStateService | None,
    graph_timeout_s: float,
    wall_started: float,
    exa_config: ExaToolConfig | None = None,
    macro_config: MacroConfig | None = None,
    forecast_node_config: ForecastNodeConfig | None = None,
    method: str = "multi_agent",
) -> PipelineSummary:
    """Freeze inputs → graph → persist → summarize (plan §9, steps 2–6)."""
    now = now_utc()

    # Step 3: forecast (persisted success or named failure, never silent).
    # I5: this runs BEFORE the llm-unavailable short-circuit — the forecast
    # needs no LLM key, and every forecast is persisted, success or named
    # failure, so provenance is measured, never asserted.
    forecast_result = forecast
    forecast_ref: str | None = None
    if forecast_result is None:
        reader = ohlc if ohlc is not None else (OhlcRepository(db) if db is not None else None)
        if reader is None:
            forecast_result = _forecast_failure(forecast_config, "forecast-skipped")
        else:
            try:
                window = await build_forecast_window(reader, forecast_config)
            except ForecastError as exc:
                forecast_result = _forecast_failure(forecast_config, exc.error_code)
            else:
                engine = forecaster if forecaster is not None else get_forecaster(forecast_config)
                forecast_result = await engine.forecast(window)
    # P1-2: stamp the model's own recent terminal band widths onto the result
    # so the Forecast node computes `uncertainty` as a percentile, not an LLM
    # self-report. Read BEFORE the save below so the baseline is the *prior*
    # forecasts ("your last 200 forecasts"), never self-included. On any read
    # failure the history stays empty and the node keeps the LLM value.
    forecast_result = await _with_band_width_history(db, forecast_result)
    if db is not None:
        forecast_ref = await ForecastRepository(db).save_result(forecast_result, run_id=run_id)

    # Step 2 (continued): calendar + news (both degrade-never-raise).
    # Independent fetches — gather them off the 30–90 s budget.
    async def _snapshot() -> CalendarSnapshot:
        if calendar_snapshot is not None:
            return calendar_snapshot
        return await _load_calendar_snapshot(db, calendar_config, windows_config, now)

    async def _headlines() -> NewsResult:
        if news is not None:
            return news
        return await _load_news(db, now)

    snapshot, news_result = await asyncio.gather(_snapshot(), _headlines())

    if llm is None and (llm_config.ai_gateway_api_key or llm_config.openrouter_api_key) is None:
        # §8.4 last row: provider unreachable before the graph — never start
        # it. Cost is 0 tokens; the run is still recorded as pass, now WITH
        # the measured forecast/calendar/news provenance above (I5).
        logger.warning("pipeline: no AI_GATEWAY_API_KEY; recording llm-unavailable")
        empty = PipelineRunResult(
            run_id=run_id,
            triggered_at_ms=triggered_at_ms,
            outcome="pass",
            reason="llm-unavailable",
            proposal=None,
            violation=None,
            steps=[],
            totals=RunTotals(latency_ms=0.0, prompt_tokens=0, completion_tokens=0, cost_usd=0.0),
            forecast_degraded=not forecast_result.success,
            calendar_stale=snapshot.calendar_stale,
            news_degraded=news_result.degraded,
        )
        provenance = RunProvenance(
            forecast_ref=forecast_ref,
            forecast_degraded=not forecast_result.success,
            forecast_error=None if forecast_result.success else forecast_result.error_code,
            calendar_stale=snapshot.calendar_stale,
            calendar_reason=snapshot.degraded_reason,
            news_degraded=news_result.degraded,
            news_reason=news_result.degraded_reason,
            method=method,
        )
        if db is not None:
            await _persist_run(db, result=empty, setup=setup, provenance=provenance)
        wall_latency_ms = (time.perf_counter() - wall_started) * 1000.0
        logger.info(
            "pipeline run",
            extra=log_extra(run_id=run_id, outcome="pass", reason="llm-unavailable", cost_usd=0.0),
        )
        return _summarize(empty, provenance, wall_latency_ms)

    resolved_llm = llm if llm is not None else OpenRouterClient(llm_config)

    frozen_risk = await _build_risk_inputs(
        snapshot,
        risk_inputs=risk_inputs,
        equity=equity,
        spec=spec,
        config_service=config_service,
        runtime=runtime,
        db=db,
        now=now,
    )
    # I2: bind trader math to the live risk constants so SL/TP validation
    # cannot drift from what the engine gates on. Explicit injection wins
    # (tests), else live RiskConfig, else the versioned StrategyParams
    # defaults via default_trader_config().
    resolved_trader_config = trader_config
    if resolved_trader_config is None:
        resolved_trader_config = TraderConfig.from_risk_config(
            frozen_risk.config, fallback=default_trader_config()
        )

    # Step 4: graph with a wall-clock budget.
    # Wave 6 (plan §5 B3): build the Exa tool executor once per run — no
    # pre-fetch (v1 _load_exa deleted by design). ``None`` api_key means the
    # legacy fallback path: macro runs single-shot on Currents context.
    exa_executor: ExaMCPToolExecutor | None = None
    if exa_config is not None and exa_config.api_key is not None:
        exa_executor = ExaMCPToolExecutor(
            exa_config, cache=NewsCache(db) if db is not None else None
        )
    # M2: operator tool-iteration budgets reach the agentic nodes via
    # GraphDeps (which carries macro_config/forecast_config fields).
    # Explicit injection wins (tests / run_pipeline_for_setup resolution);
    # direct _run_once callers fall back to env defaults (never bare
    # dataclass defaults, so MACRO_MAX_TOOL_ITERS / FORECAST_MAX_TOOL_ITERS
    # env overrides still apply).
    resolved_macro = macro_config if macro_config is not None else MacroConfig.from_env()
    resolved_forecast_node = (
        forecast_node_config if forecast_node_config is not None else ForecastNodeConfig.from_env()
    )
    logger.debug(
        "pipeline: agentic tool budgets",
        extra=log_extra(
            macro_max_tool_iters=resolved_macro.max_tool_iters,
            forecast_max_tool_iters=resolved_forecast_node.max_tool_iters,
        ),
    )
    deps = GraphDeps(
        llm=resolved_llm,
        llm_config=llm_config,
        setup=setup,
        bars=bars,
        forecast=forecast_result,
        calendar=snapshot,
        news=news_result,
        risk_inputs=frozen_risk,
        run_id=run_id,
        triggered_at_ms=triggered_at_ms,
        forecast_config=resolved_forecast_node,
        macro_config=resolved_macro,
        trader_config=resolved_trader_config,
        exa_tools=exa_executor,
        forecast_tools=CalcToolExecutor(),
        method=method,
    )
    result = await asyncio.wait_for(run_graph(deps), timeout=graph_timeout_s)

    provenance = RunProvenance(
        forecast_ref=forecast_ref,
        forecast_degraded=result.forecast_degraded,
        forecast_error=None if forecast_result.success else forecast_result.error_code,
        calendar_stale=snapshot.calendar_stale,
        calendar_reason=snapshot.degraded_reason,
        news_degraded=news_result.degraded,
        news_reason=news_result.degraded_reason,
        method=method,
    )
    if db is not None:
        await _persist_run(db, result=result, setup=setup, provenance=provenance)

    wall_latency_ms = (time.perf_counter() - wall_started) * 1000.0
    logger.info(
        "pipeline run",
        extra=log_extra(
            run_id=run_id,
            outcome=result.outcome,
            reason=result.reason or reason,
            cost_usd=result.totals.cost_usd,
        ),
    )
    return _summarize(result, provenance, wall_latency_ms)


__all__ = [
    "GRAPH_TIMEOUT_S",
    "MARKER_STALE_AFTER_MS",
    "PipelineBusyError",
    "PipelineSummary",
    "default_trader_config",
    "is_pipeline_busy",
    "resolve_phase4_configs",
    "resolve_phase4_configs_with_exa",
    "run_pipeline_for_setup",
    "try_reserve_run_slot",
]
