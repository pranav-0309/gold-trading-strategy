"""AI cost audit coverage (review item M7).

Covers gateway cost extraction shapes, tool-loop rollup, run-total
aggregation, ``to_document`` round-trip, usage persistence resilience,
repository summary/list behaviour, and ``/api/ai-costs*`` validation.
Zero network: ``httpx.MockTransport`` for the real client, stub
collections for the repository, and a throwaway FastAPI app for routes.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pymongo.errors import BulkWriteError, DuplicateKeyError

from app.agents.graph import _sum_actual_cost
from app.agents.repository import (
    AgentRunsRepository,
    RunProvenance,
    StoredRun,
    _step_from_doc,
)
from app.agents.state import SetupBundle, StepRecord
from app.api import routes_costs
from app.api.auth import issue_token
from app.api.deps import get_context
from app.api.errors import register_error_handlers
from app.api.routes_costs import router as costs_router
from app.db.collections import LLM_USAGE
from app.db.models import LlmUsageDoc
from app.db.repositories import MAX_SUMMARY_GROUPS, LlmUsageRepository
from app.llm.client import OpenRouterClient, _extract_gateway_cost
from app.llm.config import AgentLLMConfig
from app.llm.fake import FakeLLM
from app.services.pipeline import _persist_llm_usage

_BODY = json.dumps({"direction": "long", "confidence": 0.8, "rationale": "Mocked."})


def _ok_payload(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "gen-1",
        "choices": [{"message": {"content": _BODY}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }
    if extra:
        payload.update(extra)
    return payload


def _make_client(handler: Any) -> OpenRouterClient:
    config = AgentLLMConfig(openrouter_api_key="test-key")
    return OpenRouterClient(
        config, transport=httpx.MockTransport(handler), backoff_base_s=0.0
    )


def _step(cost: Any = None, source: str = "missing") -> StepRecord:
    return StepRecord(
        agent="technical",
        input_hash="abc",
        output={},
        model="m",
        prompt_version="v1",
        latency_ms=1.0,
        prompt_tokens=10,
        completion_tokens=5,
        cost_usd=0.001,
        error_code=None,
        timestamp_ms=1_700_000_000_000,
        cost_usd_actual=cost,  # type: ignore[arg-type]
        cost_source=source,  # type: ignore[arg-type]
        generation_id="gen-1",
    )


# ---------------------------------------------------------------------------
# _extract_gateway_cost shapes
# ---------------------------------------------------------------------------


def test_gateway_cost_provider_metadata_shape() -> None:
    body = _ok_payload({"providerMetadata": {"gateway": {"cost": 0.0012}}})
    assert _extract_gateway_cost(body) == 0.0012


def test_gateway_cost_nested_gateway_shape() -> None:
    body = _ok_payload({"gateway": {"cost": 0.002}})
    assert _extract_gateway_cost(body) == 0.002


def test_gateway_cost_top_level_shape() -> None:
    body = _ok_payload({"cost": 0.003})
    assert _extract_gateway_cost(body) == 0.003


def test_gateway_cost_usage_shape() -> None:
    body = _ok_payload({"usage": {"prompt_tokens": 1, "cost": 0.004}})
    assert _extract_gateway_cost(body) == 0.004


def test_gateway_cost_prefers_provider_metadata_first() -> None:
    body = _ok_payload(
        {
            "providerMetadata": {"gateway": {"cost": 0.001}},
            "gateway": {"cost": 0.002},
            "cost": 0.003,
            "usage": {"cost": 0.004},
        }
    )
    assert _extract_gateway_cost(body) == 0.001


def test_gateway_cost_bool_rejected() -> None:
    assert _extract_gateway_cost(_ok_payload({"cost": True})) is None
    assert _extract_gateway_cost(_ok_payload({"cost": False})) is None


def test_gateway_cost_numeric_string_accepted() -> None:
    assert _extract_gateway_cost(_ok_payload({"cost": "0.0015"})) == 0.0015


def test_gateway_cost_nan_inf_rejected() -> None:
    assert _extract_gateway_cost(_ok_payload({"cost": float("nan")})) is None
    assert _extract_gateway_cost(_ok_payload({"cost": float("inf")})) is None
    assert _extract_gateway_cost(_ok_payload({"cost": "-inf"})) is None
    assert _extract_gateway_cost(_ok_payload({"cost": "nan"})) is None
    assert _extract_gateway_cost(_ok_payload({"cost": "inf"})) is None


def test_gateway_cost_missing_returns_none() -> None:
    assert _extract_gateway_cost(_ok_payload()) is None
    assert _extract_gateway_cost({}) is None


def test_gateway_cost_non_dict_returns_none() -> None:
    assert _extract_gateway_cost(None) is None
    assert _extract_gateway_cost([]) is None
    assert _extract_gateway_cost("cost") is None


def test_gateway_cost_non_numeric_skipped_to_next_candidate() -> None:
    body = _ok_payload({"cost": "not-a-number", "usage": {"cost": 0.009}})
    assert _extract_gateway_cost(body) == 0.009


# ---------------------------------------------------------------------------
# chat_json cost wiring
# ---------------------------------------------------------------------------


async def test_chat_json_maps_cost_and_generation_id() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_ok_payload(
                {"providerMetadata": {"gateway": {"cost": 0.001}}, "id": "gen-abc"}
            ),
        )

    result = await _make_client(handler).chat_json("technical", "sys", "user")
    assert result.cost_usd_actual == 0.001
    assert result.cost_source == "gateway"
    assert result.generation_id == "gen-abc"


async def test_chat_json_missing_cost_maps_to_missing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_ok_payload())

    result = await _make_client(handler).chat_json("technical", "sys", "user")
    assert result.cost_usd_actual is None
    assert result.cost_source == "missing"
    assert result.generation_id == "gen-1"


# ---------------------------------------------------------------------------
# tool-loop accumulation + last generation id
# ---------------------------------------------------------------------------


def _tool_call_msg(cost: float | None = None, gen_id: str = "gen-r1") -> dict[str, Any]:
    msg: dict[str, Any] = {
        "id": gen_id,
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "calc",
                                "arguments": json.dumps({"x": 1}),
                            },
                        }
                    ],
                }
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }
    if cost is not None:
        msg["providerMetadata"] = {"gateway": {"cost": cost}}
    return msg


def _final_msg(cost: float | None = None, gen_id: str = "gen-r2") -> dict[str, Any]:
    msg: dict[str, Any] = {
        "id": gen_id,
        "choices": [{"message": {"content": _BODY}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2},
    }
    if cost is not None:
        msg["cost"] = cost
    return msg


async def test_tool_loop_accumulates_cost_and_keeps_last_generation_id() -> None:
    queued = [
        _tool_call_msg(cost=0.001, gen_id="gen-first"),
        _final_msg(cost=0.002, gen_id="gen-last"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=queued.pop(0))

    async def execute(name: str, args: dict[str, Any]) -> str:
        return "ok"

    client = _make_client(handler)
    result = await client.chat_with_tools(
        "forecast", "sys", "user", tools=[{"type": "function"}], execute=execute, max_iters=3
    )
    assert result.cost_usd_actual == pytest.approx(0.003)
    assert result.cost_source == "gateway"
    assert result.generation_id == "gen-last"


async def test_tool_loop_no_costs_maps_to_missing() -> None:
    queued = [
        {
            "id": "gen-a",
            "choices": [
                {
                    "message": {
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "calc", "arguments": "{}"},
                            }
                        ],
                    }
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        },
        {"choices": [{"message": {"content": _BODY}}], "usage": {}},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=queued.pop(0))

    async def execute(name: str, args: dict[str, Any]) -> str:
        return "ok"

    result = await _make_client(handler).chat_with_tools(
        "forecast", "sys", "user", tools=[{"type": "function"}], execute=execute, max_iters=2
    )
    assert result.cost_usd_actual is None
    assert result.cost_source == "missing"


# ---------------------------------------------------------------------------
# _sum_actual_cost
# ---------------------------------------------------------------------------


def test_sum_actual_cost_none_when_no_actuals() -> None:
    assert _sum_actual_cost([]) is None
    steps = [_step(None, "missing"), _step(None, "missing")]
    assert _sum_actual_cost(steps) is None


def test_sum_actual_cost_sums_gateway_values() -> None:
    steps = [_step(0.001, "gateway"), _step(0.002, "gateway")]
    assert _sum_actual_cost(steps) == pytest.approx(0.003)


def test_sum_actual_cost_skips_nan_inf_bool_and_strings() -> None:
    steps = [
        _step(float("nan"), "gateway"),
        _step(float("inf"), "gateway"),
        _step(True, "gateway"),  # type: ignore[arg-type]
        _step("bogus", "gateway"),  # type: ignore[arg-type]
        _step("0.001", "gateway"),  # numeric string accepted
    ]
    assert _sum_actual_cost(steps) == pytest.approx(0.001)


# ---------------------------------------------------------------------------
# to_document round-trip
# ---------------------------------------------------------------------------


def _setup() -> SetupBundle:
    return SetupBundle(
        description="d",
        timeframe="M15",
        bias="bullish",
        direction="long",
        trigger_price=2650.0,
        atr=2.0,
        trigger_time_ms=1_700_000_000_000,
        reason_codes=(),
    )


def test_to_document_round_trip_preserves_cost_fields() -> None:
    step = StepRecord(
        agent="macro",
        input_hash="h",
        output={"rationale": "r"},
        model="model-x",
        prompt_version="v2",
        latency_ms=5.0,
        prompt_tokens=11,
        completion_tokens=7,
        cost_usd=0.002,
        error_code=None,
        timestamp_ms=1_700_000_000_123,
        cost_usd_actual=0.00123,
        cost_source="gateway",
        generation_id="gen-roundtrip",
    )
    run = StoredRun(
        run_id="run-1",
        triggered_at_ms=1_700_000_000_000,
        setup=_setup(),
        steps=(step,),
        provenance=RunProvenance(),
        outcome="pass",
        reason="test",
    )
    repo = AgentRunsRepository.__new__(AgentRunsRepository)
    doc = repo.to_document(run)
    raw_step = doc["steps"][0]
    assert raw_step["costUsdActual"] == 0.00123
    assert raw_step["costSource"] == "gateway"
    assert raw_step["generationId"] == "gen-roundtrip"
    restored = _step_from_doc(raw_step)
    assert restored.cost_usd_actual == 0.00123
    assert restored.cost_source == "gateway"
    assert restored.generation_id == "gen-roundtrip"


def test_step_from_doc_sanitizes_bad_cost_source_and_id() -> None:
    restored = _step_from_doc(
        {
            "agent": "technical",
            "inputHash": "h",
            "output": {},
            "model": "m",
            "promptVersion": "v",
            "latencyMs": 1.0,
            "promptTokens": 1,
            "completionTokens": 1,
            "costUsd": 0.0,
            "costUsdActual": "nope",
            "costSource": "bogus",
            "generationId": "",
            "timestamp": 5,
        }
    )
    assert restored.cost_usd_actual is None
    assert restored.cost_source == "missing"
    assert restored.generation_id is None


# ---------------------------------------------------------------------------
# FakeLLM cost hooks
# ---------------------------------------------------------------------------


async def test_fake_llm_cost_hooks_default_backward_compatible() -> None:
    llm = FakeLLM()
    assert llm.cost_usd_actual is None
    assert llm.cost_source == "missing"
    assert llm.generation_id is None
    result = await llm.chat_json("technical", "sys", "user")
    assert result.cost_usd_actual is None
    assert result.cost_source == "missing"
    assert result.generation_id is None


async def test_fake_llm_cost_hooks_scripted_single_shot() -> None:
    llm = FakeLLM(cost_usd_actual=0.004, cost_source="gateway", generation_id="gen-fake")
    result = await llm.chat_json("macro", "sys", "user")
    assert result.cost_usd_actual == 0.004
    assert result.cost_source == "gateway"
    assert result.generation_id == "gen-fake"


async def test_fake_llm_cost_hooks_scripted_tool_loop() -> None:
    from app.llm.tools import CALC_TOOL_NAME, FORECAST_TOOL_SPECS, CalcToolExecutor

    llm = FakeLLM(cost_usd_actual=0.007, cost_source="gateway", generation_id="gen-tool")
    llm.script_tools(
        "forecast",
        [
            {
                "tool_calls": [
                    {
                        "name": CALC_TOOL_NAME,
                        "args": {"last_close": 2650.0, "point_last": 2654.4},
                    }
                ]
            },
            {"final": _BODY},
        ],
    )
    result = await llm.chat_with_tools(
        "forecast",
        "sys",
        "user",
        tools=FORECAST_TOOL_SPECS,
        execute=CalcToolExecutor().execute,
    )
    assert result.cost_usd_actual == 0.007
    assert result.cost_source == "gateway"
    assert result.generation_id == "gen-tool"


# ---------------------------------------------------------------------------
# _persist_llm_usage resilience
# ---------------------------------------------------------------------------


def _pipeline_result(steps: list[StepRecord]) -> Any:
    return SimpleNamespace(run_id="run-x", outcome="pass", steps=steps)


async def test_persist_llm_usage_skips_without_db_or_steps() -> None:
    await _persist_llm_usage(None, result=_pipeline_result([_step(0.001, "gateway")]))
    await _persist_llm_usage(SimpleNamespace(), result=_pipeline_result([]))


async def test_persist_llm_usage_never_fails_run_on_db_error() -> None:
    class _BoomCollection:
        async def insert_many(self, docs: Any) -> Any:
            raise RuntimeError("mongo down")

    class _BoomDb:
        def __getitem__(self, name: str) -> Any:
            assert name == LLM_USAGE
            return _BoomCollection()

    await _persist_llm_usage(_BoomDb(), result=_pipeline_result([_step(0.001, "gateway")]))


async def test_persist_llm_usage_duplicate_key_is_noop() -> None:
    class _DupCollection:
        async def insert_many(self, docs: Any) -> Any:
            raise DuplicateKeyError("dup")

    class _DupDb:
        def __getitem__(self, name: str) -> Any:
            return _DupCollection()

    await _persist_llm_usage(_DupDb(), result=_pipeline_result([_step(0.001, "gateway")]))


async def test_persist_llm_usage_bulk_dup_is_noop_other_warns() -> None:
    class _BulkDupCollection:
        async def insert_many(self, docs: Any) -> Any:
            raise BulkWriteError({"writeErrors": [{"code": 11000}, {"code": 11000}]})

    class _BulkDupDb:
        def __getitem__(self, name: str) -> Any:
            return _BulkDupCollection()

    await _persist_llm_usage(_BulkDupDb(), result=_pipeline_result([_step(0.001, "gateway")]))

    class _BulkOtherCollection:
        async def insert_many(self, docs: Any) -> Any:
            raise BulkWriteError({"writeErrors": [{"code": 121}]})

    class _BulkOtherDb:
        def __getitem__(self, name: str) -> Any:
            return _BulkOtherCollection()

    await _persist_llm_usage(_BulkOtherDb(), result=_pipeline_result([_step(0.001, "gateway")]))


async def test_persist_llm_usage_writes_cost_and_tool_counts() -> None:
    seen: dict[str, Any] = {}

    class _OkCollection:
        async def insert_many(self, docs: list[dict[str, Any]]) -> Any:
            seen["docs"] = docs
            return SimpleNamespace(inserted_ids=[0])

    class _OkDb:
        def __getitem__(self, name: str) -> Any:
            return _OkCollection()

    step = StepRecord(
        agent="macro",
        input_hash="h",
        output={"tool_calls": [{"a": 1}, {"b": 2}]},
        model="m",
        prompt_version="v",
        latency_ms=2.0,
        prompt_tokens=4,
        completion_tokens=6,
        cost_usd=0.001,
        error_code=None,
        timestamp_ms=9,
        cost_usd_actual=0.005,
        cost_source="gateway",
        generation_id="gen-persist",
    )
    await _persist_llm_usage(_OkDb(), result=_pipeline_result([step]))  # type: ignore[arg-type]
    assert seen["docs"][0]["costUsd"] == 0.005
    assert seen["docs"][0]["costSource"] == "gateway"
    assert seen["docs"][0]["generationId"] == "gen-persist"
    assert seen["docs"][0]["toolCallCount"] == 2


# ---------------------------------------------------------------------------
# Repository: summary + list_usages with stub collections
# ---------------------------------------------------------------------------


class _FakeAggregateCursor:
    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs

    def __aiter__(self) -> Any:
        async def _gen() -> Any:
            for doc in self._docs:
                yield doc

        return _gen()


class _FakeAggCollection:
    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs
        self.seen_pipeline: list[dict[str, Any]] | None = None

    async def aggregate(self, pipeline: list[dict[str, Any]]) -> Any:
        self.seen_pipeline = pipeline
        return _FakeAggregateCursor(self._docs)


async def _run_summary(
    docs: list[dict[str, Any]], group_by: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run ``summary`` over stub docs, returning (result, pipeline)."""
    seen: list[list[dict[str, Any]]] = []

    class _CapColl(_FakeAggCollection):
        async def aggregate(self, pipeline: list[dict[str, Any]]) -> Any:
            seen.append(pipeline)
            return _FakeAggregateCursor(docs)

    class _Db:
        def __getitem__(self, name: str) -> Any:
            return _CapColl(docs)

    repo = LlmUsageRepository(_Db())  # type: ignore[arg-type]
    out = await repo.summary(group_by=group_by)
    return out, seen[0]


async def test_summary_groupings_day_agent_model() -> None:
    docs = [
        {
            "_id": "2026-09-18",
            "calls": 2,
            "promptTokens": 10,
            "completionTokens": 4,
            "totalTokens": 14,
            "costUsd": 0.003,
        },
        {
            "_id": "2026-09-19",
            "calls": 1,
            "promptTokens": 5,
            "completionTokens": 5,
            "totalTokens": 10,
            "costUsd": None,
        },
    ]
    day_id: Any = {
        "$dateToString": {"format": "%Y-%m-%d", "date": {"$toDate": "$timestamp"}}
    }
    for group_by, expected_id in (("day", day_id), ("agent", "$agent"), ("model", "$model")):
        out, pipeline = await _run_summary(docs, group_by)
        group_stage = pipeline[1]["$group"]
        assert group_stage["_id"] == expected_id
        assert out["group_by"] == group_by
        assert out["calls"] == 3
        assert out["costUsd"] == pytest.approx(0.003)
        assert out["count"] == 3


async def test_summary_unknown_group_by_single_all_bucket() -> None:
    coll = _FakeAggCollection(
        [
            {
                "_id": "all",
                "calls": 1,
                "promptTokens": 1,
                "completionTokens": 1,
                "totalTokens": 2,
                "costUsd": 0.001,
            }
        ]
    )

    class _Db:
        def __getitem__(self, name: str) -> Any:
            return coll

    repo = LlmUsageRepository(_Db())  # type: ignore[arg-type]
    out = await repo.summary(group_by="bogus")
    assert coll.seen_pipeline is not None
    assert coll.seen_pipeline[1]["$group"]["_id"] == "all"
    assert out["groups"][0]["key"] == "all"


async def test_summary_caps_groups_at_500() -> None:
    assert MAX_SUMMARY_GROUPS == 500
    docs = [
        {
            "_id": f"k-{i}",
            "calls": 1,
            "promptTokens": 1,
            "completionTokens": 1,
            "totalTokens": 2,
            "costUsd": 0.001,
        }
        for i in range(600)
    ]
    coll = _FakeAggCollection(docs)

    class _Db:
        def __getitem__(self, name: str) -> Any:
            return coll

    repo = LlmUsageRepository(_Db())  # type: ignore[arg-type]
    out = await repo.summary(group_by="agent")
    assert len(out["groups"]) == 500
    assert out["calls"] == 600


class _FakeFindCursor:
    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs

    def sort(self, *args: Any, **kwargs: Any) -> _FakeFindCursor:
        return self

    def limit(self, n: int) -> _FakeFindCursor:
        return self

    async def to_list(self, length: int) -> list[dict[str, Any]]:
        return self._docs


class _FakeFindCollection:
    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs

    def find(self, query: dict[str, Any]) -> _FakeFindCursor:
        return _FakeFindCursor(self._docs)

    async def aggregate(self, pipeline: Any) -> Any:
        return _FakeAggregateCursor([])


def _valid_usage_doc() -> dict[str, Any]:
    return LlmUsageDoc(
        runId="run-1",
        agent="technical",
        model="m",
        promptVersion="v1",
        promptTokens=10,
        completionTokens=5,
        totalTokens=15,
        costUsd=0.001,
        costSource="gateway",
        generationId="gen-1",
        latencyMs=2.0,
        timestamp=1_700_000_000_000,
    ).model_dump(by_alias=True)


async def test_list_usages_skips_malformed_docs() -> None:
    coll = _FakeFindCollection([_valid_usage_doc(), {"bogus": 1}, {"runId": 1}])

    class _Db:
        def __getitem__(self, name: str) -> Any:
            return coll

    repo = LlmUsageRepository(_Db())  # type: ignore[arg-type]
    rows = await repo.list_usages(limit=10)
    assert len(rows) == 1
    assert rows[0]["runId"] == "run-1"


async def test_list_usages_limit_zero_returns_empty() -> None:
    coll = _FakeFindCollection([_valid_usage_doc()])

    class _Db:
        def __getitem__(self, name: str) -> Any:
            return coll

    repo = LlmUsageRepository(_Db())  # type: ignore[arg-type]
    assert await repo.list_usages(limit=0) == []


# ---------------------------------------------------------------------------
# Routes validation
# ---------------------------------------------------------------------------


def _costs_app(monkeypatch: pytest.MonkeyPatch) -> tuple[FastAPI, str]:
    from app.settings import Settings

    settings = Settings(
        _env_file=None,
        dashboard_username="operator",
        dashboard_password="s3cret",
        dashboard_token_secret="unit-test-secret",
    )
    stub = SimpleNamespace(settings=settings, db=SimpleNamespace())
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(costs_router)
    app.dependency_overrides[get_context] = lambda: stub
    token = issue_token(settings, "operator").token
    return app, f"Bearer {token}"


def _client(app: FastAPI, auth: str | None) -> httpx.AsyncClient:
    headers = {} if auth is None else {"Authorization": auth}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers
    )


async def test_cost_routes_require_auth() -> None:
    app, _ = _costs_app(pytest.MonkeyPatch())
    async with _client(app, None) as client:
        assert (await client.get("/api/ai-costs")).status_code == 401
        assert (await client.get("/api/ai-costs/summary")).status_code == 401


async def test_summary_bad_group_by_is_422() -> None:
    app, auth = _costs_app(pytest.MonkeyPatch())
    async with _client(app, auth) as client:
        response = await client.get("/api/ai-costs/summary", params={"groupBy": "bogus"})
    assert response.status_code == 422


async def test_list_limit_bounds_are_422() -> None:
    app, auth = _costs_app(pytest.MonkeyPatch())
    async with _client(app, auth) as client:
        assert (await client.get("/api/ai-costs", params={"limit": 0})).status_code == 422
        assert (await client.get("/api/ai-costs", params={"limit": 501})).status_code == 422


async def test_list_max_length_is_422() -> None:
    app, auth = _costs_app(pytest.MonkeyPatch())
    async with _client(app, auth) as client:
        response = await client.get("/api/ai-costs", params={"runId": "x" * 201})
    assert response.status_code == 422


async def test_list_and_summary_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    app, auth = _costs_app(monkeypatch)
    row = _valid_usage_doc()

    class _FakeRepo:
        def __init__(self, db: Any) -> None:
            _ = db

        async def list_usages(self, **kwargs: Any) -> list[dict[str, Any]]:
            assert kwargs["limit"] == 200
            return [row]

        async def summary(self, **kwargs: Any) -> dict[str, Any]:
            assert kwargs["group_by"] == "day"
            return {"calls": 1, "count": 1, "groups": [], "group_by": "day"}

    monkeypatch.setattr(routes_costs, "LlmUsageRepository", _FakeRepo)
    async with _client(app, auth) as client:
        listed = await client.get("/api/ai-costs")
        assert listed.status_code == 200
        assert listed.json()[0]["runId"] == "run-1"
        summarized = await client.get("/api/ai-costs/summary", params={"groupBy": "day"})
        assert summarized.status_code == 200
        assert summarized.json()["group_by"] == "day"


async def test_routes_costs_registered() -> None:
    paths = sorted({route.path for route in routes_costs.router.routes})
    assert "/api/ai-costs" in paths
    assert "/api/ai-costs/summary" in paths
