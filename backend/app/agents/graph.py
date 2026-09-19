"""LangGraph wiring: fan-out analysts → trader → terminal risk gate (plan §8.3).

HARD RULE (plan §4): this is the ONLY module that may import ``langgraph``.
Technical + Forecast + Macro run in parallel branches; their outputs join into
Trader; the Trader's proposal flows into the Risk node, which is terminal.
TimesFM inference runs once, before the graph, and its result is injected via
``GraphDeps`` — the Forecast node interprets, never re-invokes.

Failure mapping (§8.4) is owned by :func:`run_pipeline`: analyst slots marked
``unavailable`` flow through, the trader short-circuits to ``pass`` with
``llm-unavailable`` when every analyst is down, and the risk verdict maps to
the contract outcome (``trade``/``pass``/``veto``).
"""

from __future__ import annotations

import math
import operator
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents.forecast_node import ForecastNodeConfig, run_forecast
from app.agents.macro import MacroConfig, run_macro
from app.agents.risk_node import RiskInputs, RiskVerdict, run_risk, verdict_to_step_output
from app.agents.state import (
    AnalystResult,
    BarBundle,
    LLMClient,
    RunTotals,
    SetupBundle,
    StepRecord,
    TraderProposal,
    now_ms,
    sha256_hex,
)
from app.agents.technical import TechnicalConfig, run_technical
from app.agents.trader import TraderConfig, TraderResult, run_trader
from app.forecast.interface import ForecastResult
from app.llm.config import AgentLLMConfig
from app.llm.tools import CalcToolExecutor
from app.news.currents import NewsResult
from app.news.windows import CalendarSnapshot

if TYPE_CHECKING:
    # ToolExecutor is typing-only here: importing exa_tools at runtime would
    # pull httpx/NewsCache into the graph module (import cycle risk).
    from app.llm.tools import ToolExecutor


@dataclass(frozen=True, slots=True)
class GraphDeps:
    """Everything the graph needs, frozen before the run (plan §9, step 2)."""

    llm: LLMClient
    llm_config: AgentLLMConfig
    setup: SetupBundle
    bars: BarBundle
    forecast: ForecastResult
    calendar: CalendarSnapshot
    news: NewsResult
    risk_inputs: RiskInputs
    run_id: str
    triggered_at_ms: int
    technical_config: TechnicalConfig | None = None
    forecast_config: ForecastNodeConfig | None = None
    macro_config: MacroConfig | None = None
    trader_config: TraderConfig | None = None
    # Wave 6 (plan §5 B3): tool executors for the agentic nodes. ``None``
    # means the legacy single-shot path — macro falls back to ``chat_json``
    # on Currents context, forecast falls back to a local calculator.
    exa_tools: ToolExecutor | None = None  # ExaMCPToolExecutor for macro
    forecast_tools: ToolExecutor | None = None  # CalcToolExecutor for forecast


class TradingState(TypedDict, total=False):
    """State carried through the graph (plan §8.1)."""

    technical: AnalystResult
    forecast_out: AnalystResult
    macro_out: AnalystResult
    trader: TraderResult
    risk: RiskVerdict
    steps: Annotated[list[StepRecord], operator.add]
    forecast_degraded: bool


@dataclass(frozen=True, slots=True)
class PipelineRunResult:
    """Mapped run outcome: contract outcome + sized proposal/violation + audit."""

    run_id: str
    triggered_at_ms: int
    outcome: Literal["trade", "pass", "veto"]
    reason: str | None
    proposal: dict[str, Any] | None
    violation: dict[str, Any] | None
    steps: list[StepRecord]
    totals: RunTotals
    forecast_degraded: bool
    calendar_stale: bool
    news_degraded: bool


def _sum_actual_cost(steps: list[StepRecord]) -> float | None:
    """Sum gateway actual costs; None when no step reported one.

    Non-numeric or non-finite step values are skipped (a corrupt step must
    not poison the run total); never raises.
    """
    actuals: list[float] = []
    for step in steps:
        value = getattr(step, "cost_usd_actual", None)
        if value is None or isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(number):
            continue
        actuals.append(number)
    if not actuals:
        return None
    return float(sum(actuals))


def _risk_step(verdict: RiskVerdict, proposal: TraderProposal) -> StepRecord:
    carried: dict[str, Any] = {
        "decision": proposal.decision,
        "direction": proposal.direction,
        "entry": proposal.entry,
        "sl": proposal.sl,
        "tp": proposal.tp,
    }
    return StepRecord(
        agent="risk",
        input_hash=sha256_hex(
            f"risk:{proposal.decision}:{proposal.direction}:{proposal.entry}"
            f":{proposal.sl}:{proposal.tp}:{proposal.reason or ''}"
        ),
        output=verdict_to_step_output(verdict, carried),
        model="phase3-risk-engine",
        prompt_version="n/a",
        latency_ms=verdict.latency_ms,
        prompt_tokens=0,
        completion_tokens=0,
        cost_usd=0.0,
        error_code=None if verdict.outcome == "trade" else verdict.reason,
        timestamp_ms=now_ms(),
        # The risk gate is a local engine, not an LLM call: no gateway
        # cost or generation id — passed explicitly so the audit fields
        # are never left to an implicit default.
        cost_usd_actual=None,
        cost_source="missing",
        generation_id=None,
    )


def build_graph(deps: GraphDeps) -> Any:
    """Compile the fan-out → trader → risk graph bound to ``deps``."""
    llm_config = deps.llm_config

    async def technical_node(state: TradingState) -> dict[str, Any]:
        result = await run_technical(deps.bars, deps.llm, llm_config, deps.technical_config)
        return {"technical": result, "steps": [result.step]}

    async def forecast_branch(state: TradingState) -> dict[str, Any]:
        forecast_tools: ToolExecutor = (
            deps.forecast_tools if deps.forecast_tools is not None else CalcToolExecutor()
        )
        result = await run_forecast(
            deps.forecast, deps.llm, llm_config, deps.forecast_config,
            tools=forecast_tools,
        )
        degraded = not deps.forecast.success
        return {"forecast_out": result, "steps": [result.step], "forecast_degraded": degraded}

    async def macro_node(state: TradingState) -> dict[str, Any]:
        result = await run_macro(
            deps.calendar, deps.news, deps.llm, llm_config, deps.macro_config,
            tools=deps.exa_tools,
        )
        return {"macro_out": result, "steps": [result.step]}

    async def trader_node(state: TradingState) -> dict[str, Any]:
        result = await run_trader(
            state["technical"],
            state["forecast_out"],
            state["macro_out"],
            deps.setup,
            deps.llm,
            llm_config,
            deps.trader_config,
        )
        return {"trader": result, "steps": [result.step]}

    def risk_gate(state: TradingState) -> dict[str, Any]:
        proposal = state["trader"].proposal
        carried: dict[str, Any] = asdict(proposal)
        verdict = run_risk(carried, deps.risk_inputs)
        return {"risk": verdict, "steps": [_risk_step(verdict, proposal)]}

    builder: StateGraph[TradingState] = StateGraph(TradingState)
    builder.add_node("technical", technical_node)
    builder.add_node("forecast", forecast_branch)
    builder.add_node("macro", macro_node)
    builder.add_node("trader", trader_node)
    builder.add_node("risk", risk_gate)
    builder.add_edge(START, "technical")
    builder.add_edge(START, "forecast")
    builder.add_edge(START, "macro")
    builder.add_edge("technical", "trader")
    builder.add_edge("forecast", "trader")
    builder.add_edge("macro", "trader")
    builder.add_edge("trader", "risk")
    builder.add_edge("risk", END)
    return builder.compile()


async def run_pipeline(deps: GraphDeps) -> PipelineRunResult:
    """Run one pipeline pass over frozen ``deps`` and map the §8.4 outcome."""
    graph = build_graph(deps)
    initial: TradingState = {"steps": [], "forecast_degraded": False}
    final: TradingState = await graph.ainvoke(initial)
    verdict = final["risk"]
    proposal = final["trader"].proposal
    steps = list(final.get("steps", []))
    if verdict.outcome == "trade":
        outcome: Literal["trade", "pass", "veto"] = "trade"
        reason = None
        sized: dict[str, Any] | None = {
            "direction": proposal.direction,
            "entry": proposal.entry,
            "sl": proposal.sl,
            "tp": proposal.tp,
            "lots": verdict.lots,
        }
    elif verdict.outcome == "veto":
        outcome = "veto"
        reason = verdict.reason
        sized = None
    else:
        outcome = "pass"
        # Prefer the trader's specific reason (trader-unavailable /
        # llm-unavailable / trader-pass): the risk node only sees a pass and
        # labels it generically, which must not mask the abstain cause (§8.4).
        reason = proposal.reason or verdict.reason
        sized = None
    violation: dict[str, Any] | None = None
    if verdict.violation is not None:
        violation = {
            "gate": verdict.violation.gate,
            "observed": verdict.violation.observed,
            "threshold": verdict.violation.threshold,
            "action": verdict.violation.action,
            "manual_review": verdict.violation.manual_review,
        }
    totals = RunTotals(
        latency_ms=sum(step.latency_ms for step in steps),
        prompt_tokens=sum(step.prompt_tokens for step in steps),
        completion_tokens=sum(step.completion_tokens for step in steps),
        cost_usd=sum(step.cost_usd for step in steps),
        cost_usd_actual=(
            _sum_actual_cost(steps)
        ),
        cost_source=(
            "gateway"
            if any(getattr(step, "cost_source", "missing") == "gateway" for step in steps)
            else "missing"
        ),
    )
    return PipelineRunResult(
        run_id=deps.run_id,
        triggered_at_ms=deps.triggered_at_ms,
        outcome=outcome,
        reason=reason,
        proposal=sized,
        violation=violation,
        steps=steps,
        totals=totals,
        forecast_degraded=bool(final.get("forecast_degraded", False)),
        calendar_stale=deps.calendar.calendar_stale,
        news_degraded=deps.news.degraded,
    )


__all__ = ["GraphDeps", "PipelineRunResult", "TradingState", "build_graph", "run_pipeline"]
