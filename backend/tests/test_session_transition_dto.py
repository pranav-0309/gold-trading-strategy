"""Session-transition DTO/route tests (Phase 3A).

``Position.method`` is the strategy tag the UI badges. It is carried by
:meth:`AccountService.to_position`, emitted by ``leg_to_contract_position``, and
joined onto ``GET /api/positions`` from the open trade legs. A trades-store read
failure must degrade to ``method=None``, never a 500.

The route is mounted on a throwaway app with ``get_context`` overridden to a stub
(see ``test_routes_trades.py`` for the pattern); bearer auth runs for real.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
from fastapi import FastAPI

from app.api.auth import issue_token
from app.api.deps import get_context
from app.api.errors import register_error_handlers
from app.api.routes_positions import router
from app.broker.base import AccountData, PositionData
from app.db.models import Position
from app.live.events import leg_to_contract_position
from app.services.account import AccountService
from app.settings import Settings

ENTRY = 2000.0


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        dashboard_username="operator",
        dashboard_password="s3cret",
        dashboard_token_secret="unit-test-secret",
        mt5_symbol_gold="XAUUSD-VIP",
    )


def _position(ticket: int) -> PositionData:
    return PositionData(
        ticket=ticket,
        symbol="XAUUSD-VIP",
        side="long",
        volume=1.0,
        price_open=ENTRY,
        sl=ENTRY - 10.0,
        tp=ENTRY + 20.0,
        time_ms=1_700_000_000_000,
        profit=5.0,
        swap=0.0,
    )


def _account() -> AccountData:
    return AccountData(
        login=1,
        balance=100_000.0,
        equity=100_000.0,
        margin=0.0,
        currency="USD",
        server="test",
    )


class _StubBroker:
    def __init__(self, positions: list[PositionData]) -> None:
        self._positions = positions

    async def account_info(self) -> AccountData:
        return _account()

    async def positions(self) -> list[PositionData]:
        return self._positions


class _StubTrades:
    def __init__(
        self,
        legs: list[dict[str, Any]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self._legs = legs or []
        self._error = error
        self.list_open_calls = 0

    async def list_open(self) -> list[dict[str, Any]]:
        self.list_open_calls += 1
        if self._error is not None:
            raise self._error
        return self._legs


def _app_for(trades: _StubTrades) -> tuple[FastAPI, str]:
    settings = _settings()
    stub = SimpleNamespace(
        settings=settings,
        broker=_StubBroker([_position(101), _position(201)]),
        aggregator=SimpleNamespace(forming=lambda *args, **kwargs: None),
        account=AccountService(object(), object()),  # type: ignore[arg-type]
        trades=trades,
    )
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: stub
    token = issue_token(settings, "operator").token
    return app, f"Bearer {token}"


def _client(app: FastAPI, auth: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": auth},
    )


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


def test_position_method_defaults_to_none() -> None:
    base = {
        "id": "1",
        "direction": "long",
        "lots": 1.0,
        "entry": ENTRY,
        "sl": ENTRY - 10.0,
        "tp": ENTRY + 20.0,
        "openedAt": 1_700_000_000_000,
        "currentPrice": ENTRY,
        "pnl": 0.0,
        "pnlPct": 0.0,
    }
    assert Position(**base).method is None
    assert Position(**base, method="session_transition").method == "session_transition"


def test_to_position_carries_method() -> None:
    account = AccountService(object(), object())  # type: ignore[arg-type]
    tagged = account.to_position(_position(101), ENTRY, 100_000.0, method="session_transition")
    untagged = account.to_position(_position(201), ENTRY, 100_000.0)
    assert tagged.method == "session_transition"
    assert untagged.method is None


def test_leg_to_contract_position_carries_method() -> None:
    leg = {
        "ticket": "1",
        "direction": "long",
        "lots": 1.0,
        "entry": ENTRY,
        "sl": ENTRY - 10.0,
        "tp": ENTRY + 20.0,
        "openedAt": 1_700_000_000_000,
        "method": "session_transition",
    }
    tagged = leg_to_contract_position(leg, current_price=ENTRY, pnl=0.0, equity=100_000.0)
    assert tagged["method"] == "session_transition"
    leg.pop("method")
    untagged = leg_to_contract_position(leg, current_price=ENTRY, pnl=0.0, equity=100_000.0)
    assert untagged["method"] is None


# ---------------------------------------------------------------------------
# GET /api/positions
# ---------------------------------------------------------------------------


async def test_positions_join_leg_methods() -> None:
    trades = _StubTrades(
        legs=[
            {"ticket": "101", "method": "session_transition"},
            {"ticket": "201", "method": "detector_only"},
        ]
    )
    app, auth = _app_for(trades)
    async with _client(app, auth) as client:
        response = await client.get("/api/positions")
    assert response.status_code == 200
    body = response.json()
    assert {item["id"]: item["method"] for item in body} == {
        "101": "session_transition",
        "201": "detector_only",
    }
    assert trades.list_open_calls == 1


async def test_positions_join_failure_degrades_to_none() -> None:
    app, auth = _app_for(_StubTrades(error=RuntimeError("trades store down")))
    async with _client(app, auth) as client:
        response = await client.get("/api/positions")
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 2
    assert all(item["method"] is None for item in body)
