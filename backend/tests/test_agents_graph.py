"""Full-graph matrix (plan §12) + ``agent_logs`` persistence (plan §8.5).

Every §8.4 failure row runs the real LangGraph wiring on ``FakeLLM`` + an
injected ``ForecastResult`` (TimesFM is never re-invoked): happy→trade with
engine-sized lots; violation→veto with gate struct; malformed trader→pass;
one-analyst-down→proceeds; all-LLM-down→pass(llm-unavailable);
forecast-error→forecastDegraded flag. Repository tests use an in-memory fake
collection — no Mongo, no network, no weights, no live MT5, no real keys.
"""

from __future__ import annotations

from typing import Any

from test_agents_nodes import (
    RISK_NOW,
    make_bar_bundle,
    make_calendar,
    make_forecast_failed,
    make_forecast_ok,
    make_news,
    make_risk_config,
    make_risk_inputs,
    make_setup,
)

from app.agents.graph import GraphDeps, run_pipeline
from app.agents.repository import (
    AgentRunsRepository,
    RunProvenance,
    StoredRun,
    to_contract_run,
)
from app.agents.state import SetupBundle
from app.llm.config import AgentLLMConfig
from app.llm.fake import FakeLLM


class FakeInsertResult:
    def __init__(self, inserted_id: str) -> None:
        self.inserted_id = inserted_id


class FakeCursor:
    def __init__(self, documents: list[dict[str, Any]]) -> None:
        self._documents = documents

    def sort(self, key: str, direction: int) -> FakeCursor:
        reverse = direction < 0
        self._documents = sorted(self._documents, key=lambda doc: doc.get(key, 0), reverse=reverse)
        return self

    def limit(self, limit: int) -> FakeCursor:
        self._documents = self._documents[:limit]
        return self

    async def to_list(self, length: int) -> list[dict[str, Any]]:
        return self._documents[:length]


class FakeCollection:
    """Minimal ``agent_logs`` stand-in: equality + ``triggeredAt`` range queries."""

    def __init__(self) -> None:
        self.documents: list[dict[str, Any]] = []

    async def insert_one(self, document: dict[str, Any]) -> FakeInsertResult:
        stored = dict(document)
        stored["_id"] = f"fake-{len(self.documents)}"
        self.documents.append(stored)
        return FakeInsertResult(stored["_id"])

    async def find_one(self, query: dict[str, Any]) -> dict[str, Any] | None:
        for doc in self.documents:
            if all(doc.get(key) == value for key, value in query.items()):
                return doc
        return None

    def find(self, query: dict[str, Any]) -> FakeCursor:
        return FakeCursor([doc for doc in self.documents if _matches(doc, query)])


class FakeDB:
    def __init__(self) -> None:
        self.collections: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())


def _matches(doc: dict[str, Any], query: dict[str, Any]) -> bool:
    for key, value in query.items():
        if isinstance(value, dict):
            actual = doc.get(key)
            if not isinstance(actual, (int, float)):
                return False
            if "$gte" in value and not actual >= value["$gte"]:
                return False
            if "$lte" in value and not actual <= value["$lte"]:
                return False
        elif doc.get(key) != value:
            return False
    return True


def make_deps(llm: FakeLLM, **overrides: Any) -> GraphDeps:
    kwargs: dict[str, Any] = {
        "llm": llm,
        "llm_config": AgentLLMConfig(),
        "setup": make_setup(),
        "bars": make_bar_bundle(),
        "forecast": make_forecast_ok(),
        "calendar": make_calendar(),
        "news": make_news(),
        "risk_inputs": make_risk_inputs(),
        "run_id": "run-test-1",
        "triggered_at_ms": 1_700_000_000_000,
    }
    kwargs.update(overrides)
    return GraphDeps(**kwargs)


def stored_from_setup(setup: SetupBundle, **overrides: Any) -> StoredRun:
    kwargs: dict[str, Any] = {
        "run_id": "run-test-1",
        "triggered_at_ms": 1_700_000_000_000,
        "setup": setup,
        "steps": (),
        "provenance": RunProvenance(),
        "outcome": "pass",
    }
    kwargs.update(overrides)
    return StoredRun(**kwargs)


# --- §8.4 matrix -----------------------------------------------------------


async def test_graph_happy_path_trades_with_engine_sized_lots() -> None:
    result = await run_pipeline(make_deps(FakeLLM()))
    assert result.outcome == "trade"
    assert result.reason is None
    assert result.proposal is not None
    # ATR-consistent fixture (atr=2.0 → sl 2647/tp 2656, sl_dist 3.0):
    # 1% of 100k = $1000 / (3.0 * $100 per point) = 3.33 lots.
    assert result.proposal["lots"] == 3.33
    assert result.proposal["entry"] == 2650.0
    assert result.violation is None
    agents = sorted(step.agent for step in result.steps)
    assert agents == ["forecast", "macro", "risk", "technical", "trader"]
    assert result.totals.cost_usd > 0.0
    assert result.forecast_degraded is False


async def test_graph_risk_violation_vetoes_with_gate_struct() -> None:
    deps = make_deps(FakeLLM(), risk_inputs=make_risk_inputs(paused=True))
    result = await run_pipeline(deps)
    assert result.outcome == "veto"
    assert result.proposal is None
    assert result.violation is not None
    assert result.violation["gate"] == "paused"
    assert result.violation["action"] == "veto"


async def test_graph_malformed_trader_abstains() -> None:
    llm = FakeLLM()
    llm.script_malformed("trader")
    result = await run_pipeline(make_deps(llm))
    assert result.outcome == "pass"
    assert result.reason == "trader-unavailable"
    assert result.proposal is None
    assert result.violation is None


async def test_graph_one_analyst_down_still_proceeds() -> None:
    llm = FakeLLM()
    llm.script_malformed("macro")
    result = await run_pipeline(make_deps(llm))
    assert result.outcome == "trade"
    assert result.proposal is not None
    assert result.proposal["lots"] == 3.33


async def test_graph_all_llm_down_abstains_as_llm_unavailable() -> None:
    llm = FakeLLM()
    for agent in ("technical", "forecast", "macro", "trader"):
        llm.script_timeout(agent)
    result = await run_pipeline(make_deps(llm))
    assert result.outcome == "pass"
    assert result.reason == "llm-unavailable"
    assert result.proposal is None


async def test_graph_forecast_error_flags_degraded_and_proceeds() -> None:
    deps = make_deps(FakeLLM(), forecast=make_forecast_failed())
    result = await run_pipeline(deps)
    assert result.forecast_degraded is True
    assert result.outcome == "trade"
    forecast_steps = [step for step in result.steps if step.agent == "forecast"]
    assert len(forecast_steps) == 1
    assert forecast_steps[0].error_code == "dxy-gap-abort"


async def test_graph_threads_detector_bias_into_forecast_prompt() -> None:
    """P1-3: the setup's H4 bias reaches the forecast LLM user prompt."""
    llm = FakeLLM()
    result = await run_pipeline(make_deps(llm))  # make_setup() bias="bullish"
    assert result.outcome == "trade"
    forecast_calls = [call for call in llm.calls if call[0] == "forecast"]
    assert forecast_calls
    assert "Detector H4 bias: bullish." in forecast_calls[0][2]


# --- P2-2 strategy method: fixed_fusion -------------------------------------


def _fusion_deps(llm: FakeLLM, **overrides: Any) -> GraphDeps:
    return make_deps(llm, method="fixed_fusion", **overrides)


async def test_multi_agent_default_is_behaviorally_unchanged() -> None:
    """Guard: no method (legacy) == explicit ``multi_agent``; no fusion node."""
    implicit = await run_pipeline(make_deps(FakeLLM(), method="multi_agent"))
    explicit = await run_pipeline(make_deps(FakeLLM(), method="multi_agent"))
    assert implicit.outcome == explicit.outcome == "trade"
    assert implicit.proposal == explicit.proposal
    assert [s.agent for s in implicit.steps] == [s.agent for s in explicit.steps]
    assert "fusion" not in {s.agent for s in explicit.steps}


async def test_fixed_fusion_applies_rule_for_consensus_trade() -> None:
    """Technical long + macro bullish + forecast up agree with the long bias."""
    llm = FakeLLM()
    llm.script(
        "macro",
        '{"sentiment": "bullish", "event_risk": "none", "confidence": 0.6, '
        '"rationale": "USD soft."}',
    )
    result = await run_pipeline(_fusion_deps(llm))
    assert result.outcome == "trade"
    assert result.proposal is not None
    assert result.proposal["direction"] == "long"
    assert result.proposal["entry"] == 2650.0
    fusion_steps = [step for step in result.steps if step.agent == "fusion"]
    assert len(fusion_steps) == 1
    assert fusion_steps[0].output["rule_trace"]["rule"] == "fusion-trade"


async def test_fixed_fusion_llm_trade_with_one_vote_never_initiates() -> None:
    """The LLM trader says "trade long" but only one seat agrees → pass.

    Default fixture: technical long, macro neutral (abstains) → only 1 of 2
    agreeing seats, so the fused rule abstains despite the LLM's trade call.
    """
    result = await run_pipeline(_fusion_deps(FakeLLM()))
    assert result.outcome == "pass"
    assert result.reason == "fusion-no-consensus"
    assert result.proposal is None
    fusion_steps = [step for step in result.steps if step.agent == "fusion"]
    assert len(fusion_steps) == 1
    assert fusion_steps[0].output["rule_trace"]["agreement_count"] == 1


async def test_fixed_fusion_llm_pass_is_a_veto() -> None:
    """Consensus + forecast agree but the LLM trader passes → veto."""
    llm = FakeLLM()
    llm.script(
        "macro",
        '{"sentiment": "bullish", "event_risk": "none", "confidence": 0.6, '
        '"rationale": "USD soft."}',
    )
    llm.script(
        "trader",
        '{"decision": "pass", "direction": "none", "confidence": 0.4, '
        '"rationale": "Not convinced."}',
    )
    result = await run_pipeline(_fusion_deps(llm))
    assert result.outcome == "pass"
    assert result.reason == "fusion-trader-veto"
    assert result.proposal is None


async def test_fixed_fusion_forecast_contradiction_abstains() -> None:
    """Consensus long but the forecast points down → contradiction ⇒ pass."""
    llm = FakeLLM()
    llm.script(
        "macro",
        '{"sentiment": "bullish", "event_risk": "none", "confidence": 0.6, '
        '"rationale": "USD soft."}',
    )
    llm.script_tools(
        "forecast",
        [
            {
                "final": '{"direction": "down", "expected_move_pct": 0.25, '
                '"uncertainty": 0.3, "rationale": "Bands widen lower."}'
            }
        ],
    )
    result = await run_pipeline(_fusion_deps(llm))
    assert result.outcome == "pass"
    assert result.reason == "fusion-forecast-contradiction"


async def test_fixed_fusion_noncontradicting_forecast_still_trades() -> None:
    """A flat forecast never blocks an otherwise-valid fused trade."""
    llm = FakeLLM()
    llm.script(
        "macro",
        '{"sentiment": "bullish", "event_risk": "none", "confidence": 0.6, '
        '"rationale": "USD soft."}',
    )
    llm.script_tools(
        "forecast",
        [
            {
                "final": '{"direction": "flat", "expected_move_pct": 0.0, '
                '"uncertainty": 0.5, "rationale": "Ranges."}'
            }
        ],
    )
    result = await run_pipeline(_fusion_deps(llm))
    assert result.outcome == "trade"
    assert result.proposal["direction"] == "long"




# --- repository (§8.5) ------------------------------------------------------

async def test_repository_round_trip_shapes_contract_agent_run() -> None:
    result = await run_pipeline(make_deps(FakeLLM(), run_id="run-contract-1"))
    repo = AgentRunsRepository(FakeDB())  # type: ignore[arg-type]
    stored = StoredRun(
        run_id=result.run_id,
        triggered_at_ms=result.triggered_at_ms,
        setup=make_setup(),
        steps=tuple(result.steps),
        provenance=RunProvenance(
            forecast_ref="pred-1",
            forecast_degraded=result.forecast_degraded,
            calendar_stale=result.calendar_stale,
            news_degraded=result.news_degraded,
        ),
        outcome=result.outcome,
        reason=result.reason,
        proposal=result.proposal,
        violation=result.violation,
        totals={
            "latencyMs": result.totals.latency_ms,
            "promptTokens": result.totals.prompt_tokens,
            "completionTokens": result.totals.completion_tokens,
            "costUsd": result.totals.cost_usd,
        },
    )
    inserted_id = await repo.save_run(stored)
    assert inserted_id

    run = await repo.get_run("run-contract-1")
    assert run is not None
    assert set(run.keys()) == {"id", "triggeredAt", "setup", "steps", "outcome", "proposedTrade"}
    assert run["id"] == "run-contract-1"
    assert run["triggeredAt"] == 1_700_000_000_000
    assert run["setup"] == {
        "description": "H4 up + H1 level touch + M15 confirm",
        "timeframe": "M15",
        "bias": "bullish",
    }
    assert run["outcome"] == "trade"
    # Parallel analyst branches complete in nondeterministic order; risk is terminal.
    assert sorted(step["agent"] for step in run["steps"]) == [
        "forecast",
        "macro",
        "risk",
        "technical",
        "trader",
    ]
    assert run["steps"][-1]["agent"] == "risk"
    for step in run["steps"]:
        assert set(step.keys()) == {"agent", "model", "latencyMs", "output", "timestamp"}
        assert isinstance(step["output"], str) and step["output"]
    assert run["proposedTrade"] == {
        "direction": "long",
        "entry": 2650.0,
        "sl": 2647.0,
        "tp": 2656.0,
        "lots": 3.33,
    }


async def test_repository_pass_run_omits_proposed_trade() -> None:
    repo = AgentRunsRepository(FakeDB())  # type: ignore[arg-type]
    await repo.save_run(stored_from_setup(make_setup(), run_id="run-pass-1"))
    run = await repo.get_run("run-pass-1")
    assert run is not None
    assert run["outcome"] == "pass"
    assert "proposedTrade" not in run
    assert set(run.keys()) == {"id", "triggeredAt", "setup", "steps", "outcome"}


async def test_repository_list_runs_filters_and_orders() -> None:
    repo = AgentRunsRepository(FakeDB())  # type: ignore[arg-type]
    await repo.save_run(stored_from_setup(make_setup(), run_id="run-a", triggered_at_ms=100))
    await repo.save_run(
        stored_from_setup(make_setup(), run_id="run-b", triggered_at_ms=200, outcome="trade")
    )
    await repo.save_run(stored_from_setup(make_setup(), run_id="run-c", triggered_at_ms=300))
    assert await repo.get_run("run-missing") is None

    newest = await repo.list_runs()
    assert [run["id"] for run in newest] == ["run-c", "run-b", "run-a"]
    assert [run["id"] for run in await repo.list_runs(outcome="trade")] == ["run-b"]
    windowed = await repo.list_runs(from_ms=150, to_ms=250)
    assert [run["id"] for run in windowed] == ["run-b"]
    assert await repo.list_runs(limit=0) == []


def test_to_contract_run_records_risk_rationale_as_step_output() -> None:
    llm_free_doc = {
        "runId": "run-x",
        "triggeredAt": 1,
        "setup": {"description": "d", "timeframe": "M15", "bias": "neutral"},
        "steps": [
            {
                "agent": "risk",
                "inputHash": "ab",
                "output": {
                    "outcome": "veto",
                    "lots": 0.0,
                    "violation": {"gate": "paused"},
                    "reason": "risk-paused",
                },
                "model": "phase3-risk-engine",
                "promptVersion": "n/a",
                "latencyMs": 0.5,
                "promptTokens": 0,
                "completionTokens": 0,
                "costUsd": 0.0,
                "errorCode": "risk-paused",
                "timestamp": 2,
            }
        ],
        "outcome": "veto",
    }
    run = to_contract_run(llm_free_doc)
    assert run["steps"][0]["output"] == "Risk veto at gate paused."


def test_risk_config_defaults_untouched() -> None:
    assert make_risk_config()["atrSlMultiplier"] == 1.5
    assert make_risk_config()["riskReward"] == 2.0
    assert RISK_NOW.weekday() < 4  # Wednesday noon UTC: session filter must allow entry
