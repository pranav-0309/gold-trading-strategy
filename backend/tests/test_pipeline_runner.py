"""Pipeline runner tests (plan §12 runner row, §13 step 10).

Zero network, zero weights, zero MT5: ``FakeLLM`` + injected forecast /
calendar / news / risk inputs, an in-memory fake db (local fixtures only —
conftest.py is foundation-owned). Covers: happy-path trade with sized lots,
transcript + prediction persistence even on failure, cost-rollup arithmetic,
single-flight busy (in-process lock + runtime marker incl. stale reclaim),
§8.4 failure mapping (malformed trader → pass, all-LLM-down → pass,
forecast-error → forecastDegraded), the no-key llm-unavailable short-circuit,
and fail-fast validation before the guard is touched.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_agents_nodes import (
    make_bar_bundle,
    make_calendar,
    make_forecast_failed,
    make_forecast_ok,
    make_news,
    make_risk_inputs,
    make_setup,
    script_forecast_ok,
)

from app.agents.state import BarBundle, SetupBundle
from app.db.repositories import RuntimeStateRepository
from app.llm.client import ChatResult
from app.llm.fake import FakeLLM
from app.services.pipeline import (
    PipelineBusyError,
    PipelineSummary,
    run_pipeline_for_setup,
)
from app.services.runtime_state import RuntimeStateService
from app.timeutil import now_utc, utc_to_epoch_ms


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
    """insert_one / find_one / update_one($set, upsert) / find over a list."""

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

    async def update_one(
        self, query: dict[str, Any], update: dict[str, Any], upsert: bool = False
    ) -> None:
        for doc in self.documents:
            if all(doc.get(key) == value for key, value in query.items()):
                doc.update(update.get("$set", {}))
                return
        if upsert:
            merged = dict(query)
            merged.update(update.get("$set", {}))
            self.documents.append(merged)

    def find(self, query: dict[str, Any]) -> FakeCursor:
        return FakeCursor([doc for doc in self.documents if _matches(doc, query)])


class FakeDB:
    def __init__(self) -> None:
        self.collections: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())


def _matches(doc: dict[str, Any], query: dict[str, Any]) -> bool:
    return all(doc.get(key) == value for key, value in query.items())


def _harness(**overrides: Any) -> dict[str, Any]:
    """Default injected-input bundle: everything frozen, no IO of any kind."""
    kwargs: dict[str, Any] = {
        "db": FakeDB(),
        "llm": FakeLLM(),
        "forecast": make_forecast_ok(),
        "calendar_snapshot": make_calendar(),
        "news": make_news(),
        "risk_inputs": make_risk_inputs(),
    }
    kwargs.update(overrides)
    if isinstance(kwargs.get("llm"), FakeLLM):
        # Forecast runs the calculator tool loop: script one exact call so
        # the node stays valid (fail_with timeouts still take precedence).
        script_forecast_ok(kwargs["llm"])
    return kwargs


async def test_happy_path_trades_with_sized_lots_and_persists() -> None:
    harness = _harness()
    summary = await run_pipeline_for_setup(make_setup(), make_bar_bundle(), **harness)
    assert isinstance(summary, PipelineSummary)
    assert summary.outcome == "trade"
    assert summary.reason is None
    assert summary.proposal is not None
    assert summary.proposal["lots"] == 3.33
    assert summary.violation is None
    assert summary.forecast_degraded is False
    assert summary.calendar_stale is False
    assert summary.news_degraded is False
    assert len(summary.steps) == 5

    db = harness["db"]
    assert len(db["agent_logs"].documents) == 1
    stored = db["agent_logs"].documents[0]
    assert stored["runId"] == summary.run_id
    assert stored["outcome"] == "trade"
    assert len(stored["steps"]) == 5
    assert len(db["predictions"].documents) == 1
    assert db["predictions"].documents[0]["runId"] == summary.run_id


async def test_cost_rollup_matches_pricing_table() -> None:
    summary = await run_pipeline_for_setup(make_setup(), make_bar_bundle(), **_harness())
    # Four LLM steps × (10 prompt + 20 completion) tokens at 0.003/0.015 USD/1K.
    # FakeLLM reports one usage round per node; the real client sums usage
    # across tool-loop rounds (covered in test_tool_loop.py).
    assert summary.prompt_tokens == 40
    assert summary.completion_tokens == 80
    assert summary.cost_usd == pytest.approx(40 / 1000 * 0.003 + 80 / 1000 * 0.015)
    assert summary.latency_ms >= 0.0


async def test_malformed_trader_maps_to_pass_and_still_persists() -> None:
    llm = FakeLLM()
    llm.script_malformed("trader")
    harness = _harness(llm=llm)
    summary = await run_pipeline_for_setup(make_setup(), make_bar_bundle(), **harness)
    assert summary.outcome == "pass"
    assert summary.reason == "trader-unavailable"
    assert summary.proposal is None
    assert len(harness["db"]["agent_logs"].documents) == 1


async def test_all_llm_down_maps_to_pass_llm_unavailable() -> None:
    llm = FakeLLM()
    for agent in ("technical", "forecast", "macro", "trader"):
        llm.script_timeout(agent)
    harness = _harness(llm=llm)
    summary = await run_pipeline_for_setup(make_setup(), make_bar_bundle(), **harness)
    assert summary.outcome == "pass"
    assert summary.reason == "llm-unavailable"
    assert len(harness["db"]["agent_logs"].documents) == 1


async def test_forecast_error_flags_degraded_but_still_trades() -> None:
    harness = _harness(forecast=make_forecast_failed())
    summary = await run_pipeline_for_setup(make_setup(), make_bar_bundle(), **harness)
    assert summary.forecast_degraded is True
    assert summary.outcome == "trade"
    stored = harness["db"]["agent_logs"].documents[0]
    assert stored["provenance"]["forecast_error"] == "dxy-gap-abort"


async def test_no_key_short_circuits_to_pass_with_zero_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    harness = _harness()
    del harness["llm"]
    summary = await run_pipeline_for_setup(make_setup(), make_bar_bundle(), **harness)
    assert summary.outcome == "pass"
    assert summary.reason == "llm-unavailable"
    assert summary.cost_usd == 0.0
    assert summary.prompt_tokens == 0
    assert len(harness["db"]["agent_logs"].documents) == 1


async def test_missing_risk_inputs_fails_fast() -> None:
    harness = _harness()
    del harness["risk_inputs"]
    with pytest.raises(ValueError, match="risk_inputs"):
        await run_pipeline_for_setup(make_setup(), make_bar_bundle(), **harness)


class BlockingLLM:
    """Delegates to FakeLLM but blocks the first call on an event (busy test)."""

    def __init__(self, inner: FakeLLM) -> None:
        self._inner = inner
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def chat_json(self, agent: str, system: str, user: str) -> ChatResult:
        self.started.set()
        await self.release.wait()
        return await self._inner.chat_json(agent, system, user)


async def test_second_trigger_while_running_is_busy() -> None:
    blocking = BlockingLLM(FakeLLM())
    harness = _harness(llm=blocking)
    setup, bars = make_setup(), make_bar_bundle()
    first = asyncio.ensure_future(run_pipeline_for_setup(setup, bars, **harness))
    await blocking.started.wait()
    with pytest.raises(PipelineBusyError):
        await run_pipeline_for_setup(setup, bars, **_harness())
    blocking.release.set()
    summary = await first
    assert summary.outcome == "trade"
    # The skipped trigger persisted nothing.
    assert len(harness["db"]["agent_logs"].documents) == 1


async def test_runtime_marker_blocks_and_releases() -> None:
    db: FakeDB = FakeDB()
    runtime = RuntimeStateService(RuntimeStateRepository(db))
    harness = _harness(db=db, runtime=runtime)
    assert await runtime.claim_pipeline_run("other-run", now_ms=utc_to_epoch_ms(now_utc()))
    with pytest.raises(PipelineBusyError):
        await run_pipeline_for_setup(make_setup(), make_bar_bundle(), **harness)
    await runtime.release_pipeline_run("other-run")
    summary = await run_pipeline_for_setup(make_setup(), make_bar_bundle(), **harness)
    assert summary.outcome == "trade"
    state = await runtime.snapshot()
    assert state.pipelineRunId is None


async def test_stale_runtime_marker_is_reclaimed() -> None:
    db = FakeDB()
    runtime = RuntimeStateService(RuntimeStateRepository(db))
    old_ms = utc_to_epoch_ms(now_utc()) - 3_600_000
    assert await runtime.claim_pipeline_run("crashed-run", now_ms=old_ms)
    summary = await run_pipeline_for_setup(
        make_setup(), make_bar_bundle(), **_harness(db=db, runtime=runtime)
    )
    assert summary.outcome == "trade"


async def test_setup_and_bars_types_are_frozen_dataclasses() -> None:
    setup, bars = make_setup(), make_bar_bundle()
    assert isinstance(setup, SetupBundle)
    assert isinstance(bars, BarBundle)
    summary = await run_pipeline_for_setup(setup, bars, **_harness())
    assert summary.triggered_at_ms > 0
