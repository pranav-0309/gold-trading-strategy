"""Route tests for ``/api/agent-runs*`` + ``/api/predictions/latest`` (plan §12).

The router is mounted on a throwaway app with ``get_context`` overridden to a
stub; bearer auth runs for real via :func:`issue_token`, so the 401 path is
exercised. The pipeline runner and setup resolver are monkeypatched at the
routes module boundary — the fake runner executes the REAL graph on
``FakeLLM`` and persists through the real repository, so the contract shape
assertions below cover the full routes → repo path. No network, no weights,
no live MT5; ``test_db`` (real Mongo, skipped when unreachable) stores runs.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from test_agents_nodes import (
    make_bar_bundle,
    make_calendar,
    make_forecast_ok,
    make_news,
    make_risk_inputs,
    make_setup,
)

from app.agents.graph import GraphDeps, run_pipeline
from app.agents.repository import AgentRunsRepository, RunProvenance, StoredRun
from app.agents.state import BarBundle, SetupBundle
from app.api import routes_agents
from app.api.auth import issue_token
from app.api.deps import get_context
from app.api.errors import register_error_handlers
from app.api.routes_agents import router
from app.broker.fake import FakeBroker, make_spec
from app.db.client import MongoDatabase
from app.db.repositories import (
    ConfigRepository,
    ConfigVersionRepository,
    OhlcRepository,
    RuntimeStateRepository,
)
from app.forecast.interface import ForecastResult
from app.forecast.repository import ForecastRepository
from app.llm.config import AgentLLMConfig
from app.llm.fake import FakeLLM
from app.services.config_service import ConfigService
from app.services.pipeline import PipelineSummary, _release_flight
from app.services.runtime_state import RuntimeStateService
from app.settings import Settings
from app.timeutil import now_utc, utc_to_epoch_ms

GOLD = "XAUUSD-VIP"


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        dashboard_username="operator",
        dashboard_password="s3cret",
        dashboard_token_secret="unit-test-secret",
        mt5_symbol_gold=GOLD,
    )


def _broker() -> FakeBroker:
    broker = FakeBroker()
    broker.specs[GOLD] = make_spec(GOLD)
    broker.account = replace(broker.account, balance=100_000.0, equity=100_000.0)
    return broker


def _app_for(test_db: MongoDatabase) -> tuple[FastAPI, str]:
    """Mount the router with a stub context; return (app, auth header)."""
    settings = _settings()
    stub = SimpleNamespace(
        settings=settings,
        db=test_db,
        ohlc=OhlcRepository(test_db),
        broker=_broker(),
        config=ConfigService(ConfigRepository(test_db), ConfigVersionRepository(test_db)),
        runtime=RuntimeStateService(RuntimeStateRepository(test_db)),
    )
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: stub
    token = issue_token(settings, "operator").token
    return app, f"Bearer {token}"


def _client(app: FastAPI, auth: str | None) -> httpx.AsyncClient:
    headers = {} if auth is None else {"Authorization": auth}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers
    )


def _fake_resolver(
    setup: SetupBundle, bars: BarBundle
) -> Any:
    async def _resolve(ohlc: Any, gold: str) -> tuple[SetupBundle, BarBundle]:
        return setup, bars

    return _resolve


async def _poll_run(client: httpx.AsyncClient, run_id: str, tries: int = 100) -> dict[str, Any]:
    """Poll ``GET /api/agent-runs/{id}`` until the background run persists (I7)."""
    for _ in range(tries):
        response = await client.get(f"/api/agent-runs/{run_id}")
        if response.status_code == 200:
            body: dict[str, Any] = response.json()
            return body
        assert response.status_code == 404
        await asyncio.sleep(0.05)
    raise AssertionError(f"run {run_id} never persisted")


def _fake_runner(test_db: MongoDatabase, outcome: str = "trade") -> Any:
    """Real graph on FakeLLM + real persistence; returns the caller summary.

    The 202 trigger reserves the single-flight slot before spawning this fake
    in a background task, so the fake releases it in ``finally`` — mirroring
    the real runner's contract.
    """

    async def _run(setup: SetupBundle, bars: BarBundle, **kwargs: Any) -> PipelineSummary:
        try:
            llm = FakeLLM()
            if outcome == "pass":
                llm.script(
                    "trader", '{"decision": "pass", "confidence": 0.4, "rationale": "No edge."}'
                )
            deps = GraphDeps(
                llm=llm,
                llm_config=AgentLLMConfig(),
                setup=setup,
                bars=bars,
                forecast=make_forecast_ok(),
                calendar=make_calendar(),
                news=make_news(),
                risk_inputs=make_risk_inputs(),
                run_id=str(kwargs.get("run_id") or uuid4().hex),
                triggered_at_ms=1_700_000_000_000,
            )
            result = await run_pipeline(deps)
            await AgentRunsRepository(test_db).save_run(
                StoredRun(
                    run_id=result.run_id,
                    triggered_at_ms=result.triggered_at_ms,
                    setup=setup,
                    steps=tuple(result.steps),
                    provenance=RunProvenance(forecast_ref="pred-1"),
                    outcome=result.outcome,
                    reason=result.reason,
                    proposal=result.proposal,
                    violation=result.violation,
                    totals={
                        "latency_ms": result.totals.latency_ms,
                        "prompt_tokens": result.totals.prompt_tokens,
                        "completion_tokens": result.totals.completion_tokens,
                        "cost_usd": result.totals.cost_usd,
                    },
                )
            )
            return PipelineSummary(
                run_id=result.run_id,
                triggered_at_ms=result.triggered_at_ms,
                outcome=result.outcome,
                reason=result.reason,
                proposal=result.proposal,
                violation=result.violation,
                cost_usd=result.totals.cost_usd,
                latency_ms=result.totals.latency_ms,
                prompt_tokens=result.totals.prompt_tokens,
                completion_tokens=result.totals.completion_tokens,
                forecast_degraded=result.forecast_degraded,
                calendar_stale=result.calendar_stale,
                news_degraded=result.news_degraded,
                steps=tuple(result.steps),
            )
        finally:
            _release_flight()

    return _run


def _patch_run_path(
    monkeypatch: pytest.MonkeyPatch, test_db: MongoDatabase, **overrides: Any
) -> tuple[SetupBundle, BarBundle]:
    setup, bars = make_setup(), make_bar_bundle()
    monkeypatch.setattr(routes_agents, "_resolve_setup", _fake_resolver(setup, bars))
    monkeypatch.setattr(
        routes_agents, "run_pipeline_for_setup", _fake_runner(test_db, **overrides)
    )
    return setup, bars


# ---------------------------------------------------------------------------
# POST /api/agent-runs/run
# ---------------------------------------------------------------------------


async def test_post_run_returns_202_then_pollable_contract_run(
    test_db: MongoDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I7: POST returns 202 immediately; the run is polled via GET (no 30 s await)."""
    _patch_run_path(monkeypatch, test_db)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.post("/api/agent-runs/run", json={})
        assert response.status_code == 202
        accepted = response.json()
        assert accepted["status"] == "pending"
        assert accepted["runId"]
        assert response.headers.get("Retry-After") == "5"
        body = await _poll_run(client, accepted["runId"])
    assert body["outcome"] == "trade"
    assert body["setup"]["bias"] == "bullish"
    assert body["setup"]["timeframe"] == "M15"
    assert len(body["steps"]) == 5
    assert set(body["proposedTrade"]) == {"direction", "entry", "sl", "tp", "lots"}
    assert body["proposedTrade"]["lots"] == 3.33


async def test_post_run_accepts_matching_setup_id(
    test_db: MongoDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup, _ = _patch_run_path(monkeypatch, test_db)
    app, auth = _app_for(test_db)
    identity = f"{setup.timeframe}@{setup.trigger_time_ms}"
    async with _client(app, auth) as client:
        response = await client.post("/api/agent-runs/run", json={"setupId": identity})
        assert response.status_code == 202
        body = await _poll_run(client, response.json()["runId"])
    assert body["outcome"] == "trade"


async def test_post_run_rejects_stale_setup_id(
    test_db: MongoDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_run_path(monkeypatch, test_db)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.post("/api/agent-runs/run", json={"setupId": "M15@123"})
    assert response.status_code == 422


async def test_post_run_without_setup_is_422(
    test_db: MongoDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _none(ohlc: Any, gold: str) -> None:
        return None

    monkeypatch.setattr(routes_agents, "_resolve_setup", _none)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.post("/api/agent-runs/run", json={})
    assert response.status_code == 422


async def test_post_run_while_busy_is_409(
    test_db: MongoDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 202 path still reserves synchronously: a held marker → fast 409."""
    setup, bars = make_setup(), make_bar_bundle()
    monkeypatch.setattr(routes_agents, "_resolve_setup", _fake_resolver(setup, bars))
    monkeypatch.setattr(
        routes_agents, "run_pipeline_for_setup", _fake_runner(test_db)
    )
    holder = RuntimeStateService(RuntimeStateRepository(test_db))
    assert await holder.claim_pipeline_run("other-run", now_ms=utc_to_epoch_ms(now_utc()))
    app, auth = _app_for(test_db)
    try:
        async with _client(app, auth) as client:
            response = await client.post("/api/agent-runs/run", json={})
        assert response.status_code == 409
    finally:
        await holder.release_pipeline_run("other-run")


async def test_agent_routes_require_auth(
    test_db: MongoDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_run_path(monkeypatch, test_db)
    app, _ = _app_for(test_db)
    async with _client(app, None) as client:
        assert (await client.post("/api/agent-runs/run", json={})).status_code == 401
        assert (await client.get("/api/agent-runs")).status_code == 401
        assert (await client.get("/api/agent-runs/abc")).status_code == 401
        assert (await client.get("/api/predictions/latest")).status_code == 401


# ---------------------------------------------------------------------------
# GET /api/agent-runs + detail
# ---------------------------------------------------------------------------


async def _seed_runs(test_db: MongoDatabase) -> tuple[str, str]:
    repo = AgentRunsRepository(test_db)
    trade_id, pass_id = uuid4().hex, uuid4().hex
    await repo.save_run(
        StoredRun(
            run_id=trade_id,
            triggered_at_ms=1_700_000_100_000,
            setup=make_setup(),
            steps=(),
            provenance=RunProvenance(forecast_ref="pred-1"),
            outcome="trade",
            proposal={
                "direction": "long",
                "entry": 2650.0,
                "sl": 2645.0,
                "tp": 2660.0,
                "lots": 2.0,
            },
            totals={"cost_usd": 0.001},
        )
    )
    await repo.save_run(
        StoredRun(
            run_id=pass_id,
            triggered_at_ms=1_700_000_000_000,
            setup=make_setup(),
            steps=(),
            provenance=RunProvenance(),
            outcome="pass",
            reason="trader-pass",
        )
    )
    return trade_id, pass_id


async def test_list_runs_newest_first_with_outcome_filter(test_db: MongoDatabase) -> None:
    trade_id, pass_id = await _seed_runs(test_db)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        all_runs = (await client.get("/api/agent-runs")).json()
        assert [run["id"] for run in all_runs] == [trade_id, pass_id]
        assert all_runs[0]["triggeredAt"] >= all_runs[1]["triggeredAt"]
        trades = (await client.get("/api/agent-runs", params={"outcome": "trade"})).json()
        assert [run["id"] for run in trades] == [trade_id]
        assert trades[0]["proposedTrade"]["lots"] == 2.0
        windowed = (
            await client.get(
                "/api/agent-runs", params={"from": 1_700_000_050_000, "to": 1_700_000_200_000}
            )
        ).json()
        assert [run["id"] for run in windowed] == [trade_id]
        bad = await client.get("/api/agent-runs", params={"outcome": "bogus"})
    assert bad.status_code == 422


async def test_get_run_detail_has_audit_extras(test_db: MongoDatabase) -> None:
    trade_id, _ = await _seed_runs(test_db)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.get(f"/api/agent-runs/{trade_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == trade_id
    assert body["forecastRef"] == "pred-1"
    assert body["provenance"]["forecast_ref"] == "pred-1"
    assert body["totals"]["cost_usd"] == 0.001
    assert body["setupFull"]["direction"] == "long"


async def test_get_unknown_run_is_404(test_db: MongoDatabase) -> None:
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.get("/api/agent-runs/does-not-exist")
    assert response.status_code == 404


async def test_post_run_appears_in_list(
    test_db: MongoDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_run_path(monkeypatch, test_db)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        posted = await client.post("/api/agent-runs/run", json={})
        assert posted.status_code == 202
        run_id = posted.json()["runId"]
        await _poll_run(client, run_id)
        listed = (await client.get("/api/agent-runs")).json()
    assert [run["id"] for run in listed] == [run_id]


# ---------------------------------------------------------------------------
# GET /api/predictions/latest
# ---------------------------------------------------------------------------


def _forecast() -> ForecastResult:
    return make_forecast_ok()


async def test_predictions_latest_serves_bands(test_db: MongoDatabase) -> None:
    inserted = await ForecastRepository(test_db).save_result(_forecast(), run_id="run-1")
    assert inserted
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.get("/api/predictions/latest")
    assert response.status_code == 200
    body = response.json()
    assert body["runId"] == "run-1"
    assert body["success"] is True
    assert body["checkpointId"] == "timesfm-3.0-stub"
    assert body["id"]


async def test_predictions_latest_empty_is_404(test_db: MongoDatabase) -> None:
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.get("/api/predictions/latest")
    assert response.status_code == 404
