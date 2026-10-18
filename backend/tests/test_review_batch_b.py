"""Batch B review findings: cutoff threading, cooldown, concurrency, 503, parser.

Covers final-review issues 4, 7, 8, 9, 10 without touching Batch A files.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from pymongo.errors import PyMongoError

from app.api.auth import issue_token
from app.api.deps import get_context
from app.api.errors import register_error_handlers
from app.api.routes_backtest import _probe_range, router
from app.backtest.runner import _parse_range
from app.broker.base import SymbolSpec
from app.db.client import MongoDatabase
from app.db.models import DEFAULT_RISK_CONFIG, RiskConfig
from app.risk.engine import TradeIdea, drawdown_cooldown_until, evaluate
from app.risk.session import entry_allowed, is_weekend_closed
from app.settings import Settings

FRI = (2026, 9, 18)  # Friday
SUN = (2026, 9, 20)  # Sunday
WED = (2026, 9, 16)


def _utc(y: int, m: int, d: int, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=UTC)


def _spec() -> SymbolSpec:
    return SymbolSpec(
        symbol="XAUUSD-VIP",
        digits=2,
        point=0.01,
        contract_size=100.0,
        tick_value=1.0,
        volume_min=0.01,
        volume_step=0.01,
        visible=True,
    )


def _cfg(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "riskPerTradePct": 1.0,
        "dailyLossCapPct": 4.0,
        "drawdownGatePct": 5.0,
        "openRiskCapPct": 3.0,
        "maxPositionPct": 1000.0,
        "coolingOffHours": 24,
        "fridayEntryCutoffGMT": "21:30",
        "sundayReopenGMT": "22:05",
    }
    base.update(over)
    return base


# ---------------------------------------------------------------------------
# Issue 4: Friday cutoff / Sunday reopen threading
# ---------------------------------------------------------------------------


def test_weekend_closed_friday_cutoff_boundaries() -> None:
    # The shipped cutoff moved to 20:00 so the Friday entry cannot outlive the
    # broker's 20:45 last bar; the boundary is still inclusive.
    assert is_weekend_closed(_utc(*FRI, 19, 59)) is False
    assert is_weekend_closed(_utc(*FRI, 20, 1)) is True


def test_weekend_closed_sunday_reopen_boundaries() -> None:
    assert is_weekend_closed(_utc(*SUN, 22, 4)) is True
    assert is_weekend_closed(_utc(*SUN, 22, 6)) is False


def test_entry_allowed_sunday_reopen() -> None:
    allowed, _ = entry_allowed(_utc(*SUN, 22, 4))
    assert allowed is False
    allowed, _ = entry_allowed(_utc(*SUN, 22, 6))
    assert allowed is True


def test_engine_threads_default_cutoff_and_reopen() -> None:
    # Friday 22:06 is past rollover but past the 21:30 cutoff → session veto.
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=_utc(*FRI, 22, 6),
    )
    assert res.veto is not None
    assert res.veto.gate == "session"
    # Sunday 22:04 still closed; 22:06 reopened.
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=_utc(*SUN, 22, 4),
    )
    assert res.veto is not None
    assert res.veto.gate == "session"
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=_utc(*SUN, 22, 6),
    )
    assert res.veto is None


def test_engine_threads_custom_cutoff_and_reopen() -> None:
    # Late Friday cutoff re-opens Friday 22:06 (rollover already over).
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(fridayEntryCutoffGMT="23:00"),
        spec=_spec(),
        now=_utc(*FRI, 22, 6),
    )
    assert res.veto is None
    # Early Sunday reopen allows Sunday 22:04.
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(sundayReopenGMT="22:00"),
        spec=_spec(),
        now=_utc(*SUN, 22, 4),
    )
    assert res.veto is None


def test_risk_config_sunday_reopen_default_and_bounds() -> None:
    assert RiskConfig.model_validate(DEFAULT_RISK_CONFIG.model_dump()).sundayReopenGMT == ("22:05")
    base = DEFAULT_RISK_CONFIG.model_dump()
    with pytest.raises(ValidationError):
        RiskConfig(**{**base, "sundayReopenGMT": "25:00"})
    with pytest.raises(ValidationError):
        RiskConfig(**{**base, "sundayReopenGMT": "not-a-time"})


# ---------------------------------------------------------------------------
# Issue 7: drawdown cooldown path
# ---------------------------------------------------------------------------


def test_drawdown_trip_sets_cooldown_until() -> None:
    now = _utc(*WED, 15, 0)
    assert drawdown_cooldown_until(now, _cfg()) == now + timedelta(hours=24)
    assert drawdown_cooldown_until(now, _cfg(coolingOffHours=6)) == now + timedelta(hours=6)


def test_drawdown_trip_carries_manual_review() -> None:
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=95_000.0,
        config=_cfg(),
        spec=_spec(),
        now=_utc(*WED, 15, 0),
        peak_equity=100_000.0,
    )
    assert res.veto is not None
    assert res.veto.gate == "drawdown"
    assert res.veto.manual_review is True


def test_cooldown_blocks_even_after_recovery_then_clears() -> None:
    now = _utc(*WED, 15, 0)
    cooldown_until = drawdown_cooldown_until(now, _cfg())
    # Equity fully recovered but cooldown still active → cooldown violation.
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=now + timedelta(hours=1),
        peak_equity=100_000.0,
        drawdown_cooldown_until=cooldown_until,
    )
    assert res.veto is not None
    assert res.veto.gate == "drawdown"
    assert res.veto.action == "cooldown"
    assert res.veto.manual_review is True
    # After expiry the same recovered equity passes.
    res = evaluate(
        TradeIdea(sl_distance=3.0, price=2650.0),
        equity=100_000.0,
        config=_cfg(),
        spec=_spec(),
        now=now + timedelta(hours=25),
        peak_equity=100_000.0,
        drawdown_cooldown_until=cooldown_until,
    )
    assert res.veto is None


# ---------------------------------------------------------------------------
# Issue 8: no dead concurrency setting; single-run cap lives in the runner
# ---------------------------------------------------------------------------


def test_no_dead_concurrency_setting() -> None:
    settings = Settings(
        _env_file=None,
        dashboard_username="operator",
        dashboard_password="s3cret",
        dashboard_token_secret="unit-test-secret",
    )
    assert not hasattr(settings, "backtest_max_concurrent")
    assert settings.backtest_max_points == 2000


async def test_second_run_while_active_is_409(test_db: MongoDatabase) -> None:
    from uuid import uuid4

    from app.api.routes_backtest import _probe_range as probe
    from app.backtest.repository import BacktestRunDoc, BacktestRunRepository
    from app.backtest.runner import BacktestParams, BacktestRunner

    window = probe("2026-09-01", "2026-09-17")
    assert window is not None
    # Plant one active run directly so the busy path needs no timing.
    run_id = uuid4().hex
    await BacktestRunRepository(test_db).insert_queued(
        BacktestRunDoc(
            id=run_id,
            params=BacktestParams(
                riskPct=1.0,
                kellyFraction=0.25,
                sessionWindows=["london"],
                biasTimeframe="H4",
                entryTimeframe="M15",
                trailingStop=False,
                dateFrom="2026-09-01",
                dateTo="2026-09-17",
                atrPeriod=14,
            ).model_dump(by_alias=True),
            strategyParams={},
            costs={},
            blockedWindows=[],
            provenance={},
            status="queued",
            progress=0.0,
            startedAt=1_700_000_000_000,
        )
    )
    runner = BacktestRunner(test_db)
    with pytest.raises(Exception) as excinfo:
        await runner.start(
            BacktestParams(
                riskPct=1.0,
                kellyFraction=0.25,
                sessionWindows=["london"],
                biasTimeframe="H4",
                entryTimeframe="M15",
                trailingStop=False,
                dateFrom="2026-09-01",
                dateTo="2026-09-17",
                atrPeriod=14,
            )
        )
    assert type(excinfo.value).__name__ == "ConcurrencyBusy"


# ---------------------------------------------------------------------------
# Issue 9: DB failure on probe/runner → 503 (not 500)
# ---------------------------------------------------------------------------


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        dashboard_username="operator",
        dashboard_password="s3cret",
        dashboard_token_secret="unit-test-secret",
        mt5_symbol_gold="XAUUSD-VIP",
    )


def _app_with_stubs(*, ohlc: Any, backtest: Any) -> tuple[FastAPI, str]:
    settings = _settings()
    stub = SimpleNamespace(settings=settings, ohlc=ohlc, backtest=backtest)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: stub
    token = issue_token(settings, "operator").token
    return app, f"Bearer {token}"


def _params(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "riskPct": 1.0,
        "kellyFraction": 0.25,
        "sessionWindows": ["london"],
        "biasTimeframe": "H4",
        "entryTimeframe": "M15",
        "trailingStop": False,
        "dateFrom": "2026-09-01",
        "dateTo": "2026-09-17",
        "atrPeriod": 14,
    }
    base.update(overrides)
    return base


async def test_history_probe_db_failure_maps_to_503() -> None:
    failing_ohlc = SimpleNamespace(get_range=AsyncMock(side_effect=PyMongoError("mongo down")))
    stub_backtest = SimpleNamespace()
    app, auth = _app_with_stubs(ohlc=failing_ohlc, backtest=stub_backtest)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": auth},
    ) as client:
        # Cache-only run: the history probe executes and its DB failure maps
        # to 503 (auto-backfill runs skip the probe and backfill instead).
        response = await client.post("/api/backtests", json=_params(autoBackfill=False))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "broker_unavailable"


async def test_runner_store_failure_maps_to_503() -> None:
    from app.backtest.runner import BacktestParams as Params

    async def _ok_range(*args: Any, **kwargs: Any) -> list[Any]:
        from app.broker.base import Bar

        return [
            Bar(time=1, open=1.0, high=1.0, low=1.0, close=1.0, volume=1),
        ]

    failing_runner = SimpleNamespace(
        start=AsyncMock(side_effect=PyMongoError("store down")),
        get=AsyncMock(return_value={}),
        list_runs=AsyncMock(return_value=[]),
        cancel=AsyncMock(return_value={}),
    )
    assert Params is not None  # keep import live for type-checkers
    ok_ohlc = SimpleNamespace(get_range=AsyncMock(side_effect=_ok_range))
    app, auth = _app_with_stubs(ohlc=ok_ohlc, backtest=failing_runner)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": auth},
    ) as client:
        response = await client.post("/api/backtests", json=_params())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "broker_unavailable"


async def test_get_run_store_failure_maps_to_503() -> None:
    failing_runner = SimpleNamespace(
        get=AsyncMock(side_effect=PyMongoError("store down")),
    )
    ok_ohlc = SimpleNamespace()
    app, auth = _app_with_stubs(ohlc=ok_ohlc, backtest=failing_runner)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": auth},
    ) as client:
        response = await client.get("/api/backtests/deadbeefdeadbeefdeadbeefdeadbeef")
    assert response.status_code == 503


# ---------------------------------------------------------------------------
# Issue 10: one date parser (probe reuses runner's)
# ---------------------------------------------------------------------------


def test_probe_range_reuses_runner_parser() -> None:
    cases = [
        ("2026-09-01", "2026-09-17"),
        ("2026-09-01T12:00:00Z", "2026-09-02T12:00:00Z"),
        ("2026-09-18", "2026-09-17"),  # inverted
        ("not-a-date", "2026-09-17"),  # unparsable
        ("", "2026-09-17"),  # empty
    ]
    for date_from, date_to in cases:
        try:
            expected: tuple[int, int] | None = _parse_range(date_from, date_to)
        except Exception:
            expected = None
        assert _probe_range(date_from, date_to) == expected
