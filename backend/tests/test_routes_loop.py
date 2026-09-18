"""Route tests for ``/api/loop/*`` (Phase 5 plan §12 routes row, §13 step 9).

Covers each loop route via ``httpx.AsyncClient`` on a throwaway app: a
contract-shaped status payload, 401 without a bearer token, 422 on a bad
stop body, 409 on a redundant start, and stop-requires-reason. The scheduler
is real (``LiveScheduler`` with an in-memory marker and stub seams) over a
``FakeBroker`` — no live MT5, no network, no keys.
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import httpx
from fastapi import FastAPI

from app.api.auth import issue_token
from app.api.deps import get_context
from app.api.errors import register_error_handlers
from app.api.routes_loop import (
    LoopController,
    build_idle_controller,
    get_loop_controller,
    router,
    set_loop_controller,
)
from app.broker.fake import FakeBroker
from app.live.lifecycle import CycleResult
from app.live.scheduler import InMemoryLoopMarker, LiveScheduler
from app.settings import Settings


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        dashboard_username="operator",
        dashboard_password="s3cret",
        dashboard_token_secret="unit-test-secret",
    )


class _StubLifecycle:
    """Lifecycle seam that performs no broker reads (routes never run cycles)."""

    async def run_cycle(
        self,
        *,
        prices: Any,
        now_ms: int,
        now_utc: datetime,
        paused: bool = False,
    ) -> CycleResult:
        return CycleResult()


async def _never_pipeline(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("pipeline must not run in route tests")


async def _never_trade(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("trade must not run in route tests")


def _scheduler() -> LiveScheduler:
    return LiveScheduler(
        broker=FakeBroker(),
        marker=InMemoryLoopMarker(),
        lifecycle=_StubLifecycle(),  # type: ignore[arg-type]
        run_pipeline=_never_pipeline,  # type: ignore[arg-type]
        trade_fn=_never_trade,  # type: ignore[arg-type]
    )


def _app_with_loop(scheduler: LiveScheduler) -> tuple[FastAPI, str]:
    settings = _settings()
    stub = SimpleNamespace(settings=settings)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: stub
    set_loop_controller(app, LoopController(scheduler))
    token = issue_token(settings, "operator").token
    return app, f"Bearer {token}"


def _client(app: FastAPI, auth: str | None) -> httpx.AsyncClient:
    headers = {} if auth is None else {"Authorization": auth}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers
    )


async def test_status_is_contract_shaped() -> None:
    app, auth = _app_with_loop(_scheduler())
    async with _client(app, auth) as client:
        response = await client.get("/api/loop/status")
    assert response.status_code == 200
    body = response.json()
    assert body["state"] in ("running", "halted", "stopped")
    assert body["state"] == "running"
    assert body["reason"] is None
    assert isinstance(body["heartbeatAgeMs"], int) and body["heartbeatAgeMs"] >= 0
    assert isinstance(body["cycle"], int)
    for timeframe in ("M5", "M15", "H1", "H4"):
        assert timeframe in body["lastClosedBar"]
    assert isinstance(body["openTickets"], int)
    assert isinstance(body["parityMismatchCount"], int)
    assert isinstance(body["skipCounts"], dict)
    assert isinstance(body["totalDecisions"], int)
    assert isinstance(body["equityDriftWarned"], bool)
    assert isinstance(body["pipelineBusy"], bool)
    assert "equitySnapshotAgeMs" in body
    assert isinstance(body["unavailableStreak"], int)


async def test_routes_require_auth() -> None:
    app, _ = _app_with_loop(_scheduler())
    async with _client(app, None) as client:
        assert (await client.get("/api/loop/status")).status_code == 401
        assert (await client.post("/api/loop/start")).status_code == 401
        assert (await client.post("/api/loop/stop", json={"reason": "x"})).status_code == 401


async def test_start_conflicts_when_already_running() -> None:
    app, auth = _app_with_loop(_scheduler())
    async with _client(app, auth) as client:
        response = await client.post("/api/loop/start")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


async def test_stop_requires_reason() -> None:
    app, auth = _app_with_loop(_scheduler())
    async with _client(app, auth) as client:
        assert (await client.post("/api/loop/stop", json={})).status_code == 422
        assert (await client.post("/api/loop/stop", json={"reason": ""})).status_code == 422
        assert (await client.post("/api/loop/stop", json={"reason": "   "})).status_code == 422
        assert (await client.post("/api/loop/stop", json={"reason": 42})).status_code == 422
        stopped = await client.post("/api/loop/stop", json={"reason": "drill"})
    assert stopped.status_code == 200
    assert stopped.json()["state"] == "stopped"
    assert stopped.json()["reason"] == "drill"


async def test_stop_then_start_resumes() -> None:
    app, auth = _app_with_loop(_scheduler())
    async with _client(app, auth) as client:
        stopped = await client.post("/api/loop/stop", json={"reason": "pause entries"})
        assert stopped.status_code == 200
        status = await client.get("/api/loop/status")
        assert status.json()["state"] == "stopped"
        resumed = await client.post("/api/loop/start")
    assert resumed.status_code == 200
    assert resumed.json()["state"] == "running"
    async with _client(app, auth) as client:
        assert (await client.post("/api/loop/start")).status_code == 409


async def test_start_runs_recovery_lite_first() -> None:
    calls: list[str] = []

    async def _recovery_lite() -> None:
        calls.append("recovery-lite")

    scheduler = _scheduler()
    scheduler.stop("halted for drill")
    controller = LoopController(scheduler, recovery_lite_fn=_recovery_lite)
    app_settings = _settings()
    stub = SimpleNamespace(settings=app_settings)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: stub
    set_loop_controller(app, controller)
    token = f"Bearer {issue_token(app_settings, 'operator').token}"
    async with _client(app, token) as client:
        response = await client.post("/api/loop/start")
    assert response.status_code == 200
    assert calls == ["recovery-lite"]
    assert response.json()["state"] == "running"


async def test_idle_fallback_resolutions_do_not_share_state() -> None:
    def _bare_request() -> Any:
        return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

    first = get_loop_controller(_bare_request())
    second = get_loop_controller(_bare_request())
    assert first is not second
    assert first.snapshot().reason is None
    await first.stop("drill-one")
    assert first.snapshot().reason == "drill-one"
    assert second.snapshot().reason is None
    assert build_idle_controller() is not first
    assert build_idle_controller().snapshot().reason is None


async def test_stop_reason_too_long_rejected() -> None:
    app, auth = _app_with_loop(_scheduler())
    async with _client(app, auth) as client:
        response = await client.post("/api/loop/stop", json={"reason": "x" * 281})
    assert response.status_code == 422
