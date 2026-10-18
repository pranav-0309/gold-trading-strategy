"""Route tests for ``/api/backtests*`` (plan §12 routes row, §13 step 10).

The router is mounted on a throwaway app with ``get_context`` overridden to a
stub exposing only what the routes touch (``settings``, ``ohlc``,
``backtest``); bearer auth runs for real via :func:`issue_token`, so the 401
path is exercised. Bar seeding mirrors ``test_backtest_runner.py`` so at
least one setup fires deterministically. Also covers the Task 1 migration
rule: a Phase 2 stored config (without the new fields) still validates and
takes the defaults.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from app.api.auth import issue_token
from app.api.deps import get_context
from app.api.errors import register_error_handlers
from app.api.routes_backtest import router
from app.backtest.costs import (
    CostConfig,
    per_side_price_cost,
    round_trip_usd_cost,
)
from app.backtest.repository import BacktestRunDoc
from app.backtest.runner import BacktestRunner
from app.broker.base import Bar
from app.db.client import MongoDatabase
from app.db.models import DEFAULT_RISK_CONFIG, RiskConfig
from app.db.repositories import OhlcRepository
from app.settings import Settings

GOLD = "XAUUSD-VIP"
WED_START = int(datetime(2026, 9, 16, 12, 0, tzinfo=UTC).timestamp())


def _bar(t: int, o: float, h: float, lo: float, c: float) -> Bar:
    return Bar(time=t, open=o, high=h, low=lo, close=c, volume=1)


def _h4_long(end: int) -> list[Bar]:
    bars: list[Bar] = []
    prev = 1998.0
    for i in range(60):
        c = 2000.0 + i * 2.0
        bars.append(_bar(end - (59 - i) * 14400, prev, max(prev, c) + 1.5, min(prev, c) - 1.5, c))
        prev = c
    return bars


def _h1_span(end: int) -> list[Bar]:
    bars: list[Bar] = []
    prev = 1995.0
    for i in range(65):
        frac = abs(((i % 20) - 10) / 10)
        c = 1995.0 + 10.0 * frac
        bars.append(_bar(end - (64 - i) * 3600, prev, max(prev, c) + 1.0, min(prev, c) - 1.0, c))
        prev = c
    return bars


def _m15_alt(start: int, n: int, base: float = 2000.0) -> list[Bar]:
    bars: list[Bar] = []
    prev = base
    for i in range(n):
        c = prev + (1.0 if i % 2 == 0 else -1.0)
        bars.append(_bar(start + i * 900, prev, max(prev, c) + 1.0, min(prev, c) - 1.0, c))
        prev = c
    return bars


def _trigger_long(t: int, prev_close: float = 2000.0) -> Bar:
    return _bar(t, prev_close - 0.2, prev_close + 1.0, prev_close - 2.0, prev_close + 0.2)


def _rally(t: int, prev: float) -> Bar:
    return _bar(t, prev, prev + 1.5, prev - 0.3, prev + 1.2)


def _m15_with_trade(start: int, n_alt: int = 20, n_rally: int = 12) -> list[Bar]:
    bars = _m15_alt(start, n_alt)
    prev = bars[-1].close
    trigger = _trigger_long(start + n_alt * 900, prev)
    bars.append(trigger)
    prev = trigger.close
    for i in range(n_alt + 1, n_alt + 1 + n_rally):
        bar = _rally(start + i * 900, prev)
        bars.append(bar)
        prev = bar.close
    return bars


def _params(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "riskPct": 1.0,
        "kellyFraction": 0.25,
        "sessionWindows": ["london", "newyork"],
        "biasTimeframe": "H4",
        "entryTimeframe": "M15",
        "trailingStop": False,
        "dateFrom": "2026-09-01",
        "dateTo": "2026-09-17",
        "atrPeriod": 14,
    }
    base.update(overrides)
    return base


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        dashboard_username="operator",
        dashboard_password="s3cret",
        dashboard_token_secret="unit-test-secret",
        mt5_symbol_gold=GOLD,
    )


def _app_for(test_db: MongoDatabase) -> tuple[FastAPI, BacktestRunner, str]:
    """Mount the router with a stub context; return (app, runner, auth header)."""
    settings = _settings()
    runner = BacktestRunner(test_db)
    stub = SimpleNamespace(
        settings=settings, ohlc=OhlcRepository(test_db), backtest=runner
    )
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: stub
    token = issue_token(settings, "operator").token
    return app, runner, f"Bearer {token}"


def _client(app: FastAPI, auth: str | None) -> httpx.AsyncClient:
    headers = {} if auth is None else {"Authorization": auth}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers
    )


async def _seed_trio(test_db: MongoDatabase, m15: list[Bar]) -> None:
    repo = OhlcRepository(test_db)
    await repo.upsert_bars(GOLD, "M15", m15)
    await repo.upsert_bars(GOLD, "H1", _h1_span(m15[-1].time))
    await repo.upsert_bars(GOLD, "H4", _h4_long(m15[-1].time))


async def _insert_queued(test_db: MongoDatabase) -> str:
    """Plant a fake active run directly, so busy/cancel paths need no timing."""
    from app.backtest.repository import BacktestRunRepository

    run_id = uuid4().hex
    await BacktestRunRepository(test_db).insert_queued(
        BacktestRunDoc(
            id=run_id,
            params=_params(),
            strategyParams={},
            costs={},
            blockedWindows=[],
            provenance={},
            status="queued",
            progress=0.0,
            startedAt=1_700_000_000_000,
        )
    )
    return run_id


# ---------------------------------------------------------------------------
# Happy path + auth
# ---------------------------------------------------------------------------


async def test_post_enqueues_then_get_serves_complete(test_db: MongoDatabase) -> None:
    await _seed_trio(test_db, _m15_with_trade(WED_START))
    app, runner, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        posted = await client.post("/api/backtests", json=_params())
    assert posted.status_code == 200
    body = posted.json()
    assert body["status"] in ("queued", "running")
    assert body["params"]["entryTimeframe"] == "M15"

    final = await runner.wait_for(body["id"], timeout_s=120.0)
    assert final["status"] == "complete"

    async with _client(app, auth) as client:
        fetched = await client.get(f"/api/backtests/{body['id']}")
    assert fetched.status_code == 200
    payload = fetched.json()
    assert payload["status"] == "complete"
    assert payload["stats"]["totalTrades"] >= 1
    assert len(payload["equityCurve"]) > 0
    assert len(payload["trades"]) > 0
    assert payload.get("error") is None


async def test_routes_require_auth(test_db: MongoDatabase) -> None:
    app, _, _ = _app_for(test_db)
    async with _client(app, None) as client:
        assert (await client.post("/api/backtests", json=_params())).status_code == 401
        assert (await client.get("/api/backtests")).status_code == 401
        assert (await client.get("/api/backtests/abc")).status_code == 401
        assert (await client.delete("/api/backtests/abc")).status_code == 401


async def test_failed_run_serves_error_payload(test_db: MongoDatabase) -> None:
    await OhlcRepository(test_db).upsert_bars(GOLD, "M15", _m15_alt(WED_START, 20))
    app, runner, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        posted = await client.post("/api/backtests", json=_params())
    assert posted.status_code == 200
    final = await runner.wait_for(posted.json()["id"], timeout_s=60.0)
    assert final["status"] == "failed"  # H1/H4 context missing

    async with _client(app, auth) as client:
        fetched = await client.get(f"/api/backtests/{posted.json()['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["error"]["code"] == "INSUFFICIENT_HISTORY"


# ---------------------------------------------------------------------------
# Validation / 404 / 409
# ---------------------------------------------------------------------------


async def test_post_rejects_bad_params(test_db: MongoDatabase) -> None:
    await _seed_trio(test_db, _m15_with_trade(WED_START))
    app, _, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.post("/api/backtests", json=_params(sessionWindows=[]))
        assert response.status_code == 422
        response = await client.post("/api/backtests", json=_params(biasTimeframe="D1"))
        assert response.status_code == 422
        inverted = _params(dateFrom="2026-09-18", dateTo="2026-09-17")
        response = await client.post("/api/backtests", json=inverted)
        assert response.status_code == 422
        # In-range shape, but nothing stored there: cache-only runs still 422
        # on the probe, while the auto-backfill default enqueues instead.
        empty = _params(dateFrom="2020-01-01", dateTo="2020-02-01")
        response = await client.post("/api/backtests", json={**empty, "autoBackfill": False})
        assert response.status_code == 422


async def test_post_empty_range_with_autobackfill_enqueues(test_db: MongoDatabase) -> None:
    """Default ``autoBackfill=true`` skips the probe 422 and lets the runner try.

    The stub runner is brokerless with an empty store, so the run must fail
    asynchronously with ``NO_BARS`` — but the POST itself enqueues (200).
    """
    app, runner, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.post(
            "/api/backtests", json=_params(dateFrom="2020-01-01", dateTo="2020-02-01")
        )
    assert response.status_code == 200
    assert response.json()["status"] in ("queued", "running")
    final = await runner.wait_for(response.json()["id"], timeout_s=60.0)
    assert final["status"] == "failed"
    assert final["error"]["code"] == "NO_BARS"


async def test_post_busy_returns_409(test_db: MongoDatabase) -> None:
    await _seed_trio(test_db, _m15_with_trade(WED_START))
    await _insert_queued(test_db)
    app, _, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.post("/api/backtests", json=_params())
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


async def test_get_unknown_returns_404(test_db: MongoDatabase) -> None:
    app, _, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.get("/api/backtests/" + "deadbeef" * 4)
    assert response.status_code == 404


async def test_delete_cancels_queued_and_rejects_terminal(test_db: MongoDatabase) -> None:
    await _seed_trio(test_db, _m15_with_trade(WED_START))
    queued_id = await _insert_queued(test_db)
    app, runner, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        cancelled = await client.delete(f"/api/backtests/{queued_id}")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"
        assert (await client.delete(f"/api/backtests/{queued_id}")).status_code == 409
        assert (await client.delete("/api/backtests/" + "deadbeef" * 4)).status_code == 404

        posted = await client.post("/api/backtests", json=_params())
        run_id = posted.json()["id"]
    assert (await runner.wait_for(run_id, timeout_s=120.0))["status"] == "complete"
    async with _client(app, auth) as client:
        assert (await client.delete(f"/api/backtests/{run_id}")).status_code == 409


async def test_list_newest_first_without_curves(test_db: MongoDatabase) -> None:
    await _seed_trio(test_db, _m15_with_trade(WED_START))
    app, runner, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        first = (await client.post("/api/backtests", json=_params())).json()["id"]
    assert (await runner.wait_for(first, timeout_s=120.0))["status"] == "complete"
    async with _client(app, auth) as client:
        second = (await client.post("/api/backtests", json=_params())).json()["id"]
    assert (await runner.wait_for(second, timeout_s=120.0))["status"] == "complete"

    async with _client(app, auth) as client:
        listed = await client.get("/api/backtests")
    assert listed.status_code == 200
    rows = listed.json()
    assert [row["id"] for row in rows] == [second, first]
    for row in rows:
        assert "equityCurve" not in row and "drawdownCurve" not in row and "trades" not in row
        assert row["stats"]["totalTrades"] >= 1


# ---------------------------------------------------------------------------
# Task 4 economics: closed-trade PnLs are net of spread/slippage/commission
# ---------------------------------------------------------------------------


async def test_closed_trade_pnl_is_net_of_costs(test_db: MongoDatabase) -> None:
    """Pin the Task 4 invariant: every PnL leg goes through ``costs.py``.

    The same scripted bars run cost-free, with default spread/slippage, and
    with a per-side commission. Costs never touch the detector or sizing, so
    all three runs open/close the identical trade — and the PnL deltas must
    equal exactly the round-trip price cost plus commissions.
    """
    from app.backtest.runner import BacktestParams as Params

    await _seed_trio(test_db, _m15_with_trade(WED_START))
    runner = BacktestRunner(test_db)

    async def _run(costs: CostConfig) -> dict[str, Any]:
        run_id = await runner.start(
            Params(**_params()),
            costs=costs,
            risk_overrides={"maxPositionPct": 1000.0},
        )
        return await runner.wait_for(run_id, timeout_s=120.0)

    free = await _run(CostConfig(spread_usd=0.0, slippage_usd_per_side=0.0))
    costed = await _run(CostConfig())
    with_commission = await _run(CostConfig(commission_usd_per_side=2.0))
    assert free["status"] == costed["status"] == with_commission["status"] == "complete"

    trade_free = free["trades"][0]
    trade_costed = costed["trades"][0]
    trade_comm = with_commission["trades"][0]
    # Identical simulated trade in all three runs (costs don't move decisions).
    for trade in (trade_costed, trade_comm):
        assert trade["lots"] == trade_free["lots"]
        assert trade["openedAt"] == trade_free["openedAt"]
        assert trade["closedAt"] == trade_free["closedAt"]
        assert trade["direction"] == trade_free["direction"]

    lots = trade_free["lots"]
    sign = 1.0 if trade_free["direction"] == "long" else -1.0
    per_side = per_side_price_cost(CostConfig())
    # Entry/exit fills embed exactly one side of price worsening each.
    assert (trade_costed["entry"] - trade_free["entry"]) == pytest.approx(sign * per_side)
    assert (trade_free["exit"] - trade_costed["exit"]) == pytest.approx(sign * per_side)
    # Closed PnL delta equals the full round-trip USD cost (spread + slippage).
    assert (trade_free["pnl"] - trade_costed["pnl"]) == pytest.approx(
        round_trip_usd_cost(lots, CostConfig())
    )
    # Commission leg: same price delta plus $2 per side.
    assert (trade_free["pnl"] - trade_comm["pnl"]) == pytest.approx(
        round_trip_usd_cost(lots, CostConfig(commission_usd_per_side=2.0))
    )


# ---------------------------------------------------------------------------
# Task 1 migration: Phase 2 stored configs load with defaults
# ---------------------------------------------------------------------------


def test_old_stored_config_loads_with_new_defaults() -> None:
    phase2 = DEFAULT_RISK_CONFIG.model_dump()
    for key in (
        "weekendFlatTimeGMT",
        "fridayEntryCutoffGMT",
        "atrSlMultiplier",
        "riskReward",
        "atrTrailMultiplier",
        "breakEvenBufferPoints",
        "strategyMethod",
    ):
        phase2.pop(key)
    loaded = RiskConfig.model_validate(phase2)
    assert loaded.weekendFlatTimeGMT == "20:30 Friday"
    assert loaded.fridayEntryCutoffGMT == "20:00"
    assert loaded.atrSlMultiplier == 1.5
    assert loaded.riskReward == 2.0
    assert loaded.atrTrailMultiplier == 2.0
    assert loaded.breakEvenBufferPoints == 10
    assert loaded.strategyMethod == "detector_only"


def test_strategy_method_accepts_all_four_and_defaults_to_detector_only() -> None:
    """P2-1: every contract method validates; the model default is shipped."""
    assert DEFAULT_RISK_CONFIG.strategyMethod == "detector_only"
    # A stored config missing the field takes the default on load.
    without = DEFAULT_RISK_CONFIG.model_dump()
    without.pop("strategyMethod")
    assert RiskConfig.model_validate(without).strategyMethod == "detector_only"
    for method in ("multi_agent", "forecaster_only", "detector_only", "fixed_fusion"):
        cfg = RiskConfig(**{**DEFAULT_RISK_CONFIG.model_dump(), "strategyMethod": method})
        assert cfg.strategyMethod == method


def test_strategy_method_rejects_unknown_value() -> None:
    base = DEFAULT_RISK_CONFIG.model_dump()
    with pytest.raises(ValidationError):
        RiskConfig(**{**base, "strategyMethod": "no-such-method"})


def test_new_field_bounds_rejected() -> None:
    base = DEFAULT_RISK_CONFIG.model_dump()
    with pytest.raises(ValidationError):
        RiskConfig(**{**base, "atrSlMultiplier": 0.0})
    with pytest.raises(ValidationError):
        RiskConfig(**{**base, "riskReward": -1.0})
    with pytest.raises(ValidationError):
        RiskConfig(**{**base, "weekendFlatTimeGMT": "25:00"})
    with pytest.raises(ValidationError):
        RiskConfig(**{**base, "fridayEntryCutoffGMT": "not-a-time"})


async def test_config_save_diffs_flow_into_versions(test_db: MongoDatabase) -> None:
    from app.db.repositories import ConfigRepository, ConfigVersionRepository
    from app.services.config_service import ConfigService

    service = ConfigService(ConfigRepository(test_db), ConfigVersionRepository(test_db))
    assert (await service.get()).atrSlMultiplier == 1.5
    updated = RiskConfig(**{**DEFAULT_RISK_CONFIG.model_dump(), "atrSlMultiplier": 2.0})
    version = await service.save(updated, "tune sl")
    assert [d.param for d in version.diffs] == ["atrSlMultiplier"]
    assert (await service.get()).atrSlMultiplier == 2.0
