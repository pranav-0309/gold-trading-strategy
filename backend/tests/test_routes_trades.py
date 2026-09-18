"""Route tests for ``GET /api/trades`` (Phase 6 step 1).

The router is mounted on a throwaway app with ``get_context`` overridden to a
stub exposing only what the route touches (``settings``, ``db``); bearer auth
runs for real via :func:`issue_token`, so the 401 path is exercised. Closed
legs are seeded through the real :class:`TradeLifecycleRepository`
``record_open``/``record_close`` path, so the assertions below cover the full
routes → repo read path. No network, no live MT5; ``test_db`` (real Mongo,
skipped when unreachable) stores the legs.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pymongo.errors import PyMongoError

from app.api.auth import issue_token
from app.api.deps import get_context
from app.api.errors import register_error_handlers
from app.api.routes_trades import router
from app.db.client import MongoDatabase
from app.db.collections import TRADES
from app.live.repository import TradeLifecycleRepository
from app.main import create_app
from app.settings import Settings

OPENED_AT = 1_700_000_000_000


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        dashboard_username="operator",
        dashboard_password="s3cret",
        dashboard_token_secret="unit-test-secret",
        mt5_symbol_gold="XAUUSD-VIP",
    )


def _app_for(test_db: MongoDatabase) -> tuple[FastAPI, str]:
    """Mount the router with a stub context; return (app, auth header)."""
    settings = _settings()
    stub = SimpleNamespace(settings=settings, db=test_db)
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


async def _close_ticket(
    repo: TradeLifecycleRepository,
    ticket: str,
    *,
    direction: str = "long",
    outcome: str = "win",
    session: str = "london",
    opened_at_ms: int = OPENED_AT,
    closed_at_ms: int = OPENED_AT + 3_600_000,
    pnl: float = 10.0,
    r_multiple: float = 0.0,
    mfe: float = 0.0,
    mae: float = 0.0,
    externally_opened: bool = False,
) -> None:
    await repo.record_open(
        ticket,
        symbol="XAUUSD-VIP",
        direction=direction,  # type: ignore[arg-type]
        lots=1.0,
        entry=2000.0,
        sl=1990.0,
        tp=2020.0,
        opened_at_ms=opened_at_ms,
        session=session,
        externally_opened=externally_opened,
    )
    assert (
        await repo.record_close(
            ticket,
            exit_price=2001.0,
            closed_at_ms=closed_at_ms,
            pnl=pnl,
            outcome=outcome,  # type: ignore[arg-type]
            close_reason="test-close",
            r_multiple=r_multiple,
            mfe=mfe,
            mae=mae,
        )
        is True
    )


async def _seed_trio(repo: TradeLifecycleRepository) -> None:
    """Three closed legs with distinct filters + one open leg (excluded)."""
    await _close_ticket(
        repo,
        "111",
        direction="long",
        outcome="win",
        session="london",
        closed_at_ms=OPENED_AT + 1_000,
        pnl=10.0,
        r_multiple=1.5,
        mfe=25.0,
        mae=5.0,
    )
    await _close_ticket(
        repo,
        "222",
        direction="short",
        outcome="loss",
        session="newyork",
        closed_at_ms=OPENED_AT + 2_000,
        pnl=-8.0,
    )
    await _close_ticket(
        repo,
        "333",
        direction="long",
        outcome="breakeven",
        session="asian",
        closed_at_ms=OPENED_AT + 3_000,
        pnl=0.0,
    )
    await repo.record_open(
        "999",
        symbol="XAUUSD-VIP",
        direction="long",
        lots=1.0,
        entry=2000.0,
        sl=1990.0,
        tp=2020.0,
        opened_at_ms=OPENED_AT,
        session="london",
    )


def _raw_closed(index: int) -> dict[str, Any]:
    """Minimal closed-leg document with a distinct ``closedAt`` for ordering."""
    return {
        "ticket": f"bulk-{index}",
        "status": "closed",
        "direction": "long",
        "outcome": "win",
        "session": "london",
        "lots": 1.0,
        "entry": 2000.0,
        "exit": 2001.0,
        "openedAt": OPENED_AT,
        "closedAt": OPENED_AT + index,
        "pnl": 1.0,
        "lifecycle": [],
    }


# ---------------------------------------------------------------------------
# Auth + empty store
# ---------------------------------------------------------------------------


async def test_trades_require_auth(test_db: MongoDatabase) -> None:
    app, _ = _app_for(test_db)
    async with _client(app, None) as client:
        response = await client.get("/api/trades")
    assert response.status_code == 401


async def test_trades_empty_store_is_empty_list(test_db: MongoDatabase) -> None:
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.get("/api/trades")
    assert response.status_code == 200
    assert response.json() == []


# ---------------------------------------------------------------------------
# Listing shape + ordering + open-leg exclusion
# ---------------------------------------------------------------------------


async def test_trades_newest_first_excludes_open_legs(test_db: MongoDatabase) -> None:
    repo = TradeLifecycleRepository(test_db)
    await _seed_trio(repo)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.get("/api/trades")
    assert response.status_code == 200
    body = response.json()
    assert [trade["id"] for trade in body] == ["333", "222", "111"]
    assert "999" not in [trade["id"] for trade in body]
    newest = body[0]
    assert newest["id"] == "333" == str(newest["ticket"])
    assert newest["direction"] == "long"
    assert newest["lots"] == 1.0
    assert newest["entry"] == 2000.0
    assert newest["exit"] == 2001.0
    assert newest["openedAt"] == OPENED_AT
    assert newest["closedAt"] == OPENED_AT + 3_000
    assert newest["pnl"] == 0.0
    assert newest["outcome"] == "breakeven"
    assert newest["session"] == "asian"
    assert newest["closeReason"] == "test-close"
    assert isinstance(newest["lifecycle"], list) and newest["lifecycle"]
    first = [trade for trade in body if trade["id"] == "111"][0]
    assert first["rMultiple"] == 1.5
    assert first["mfe"] == 25.0
    assert first["mae"] == 5.0


async def test_trades_loop_closed_defaults_are_zero(test_db: MongoDatabase) -> None:
    repo = TradeLifecycleRepository(test_db)
    await _close_ticket(repo, "444", closed_at_ms=OPENED_AT + 1_000)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        body = (await client.get("/api/trades")).json()
    assert len(body) == 1
    assert body[0]["rMultiple"] == 0.0
    assert body[0]["mfe"] == 0.0
    assert body[0]["mae"] == 0.0


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------


async def test_trades_direction_filter(test_db: MongoDatabase) -> None:
    repo = TradeLifecycleRepository(test_db)
    await _seed_trio(repo)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        longs = (await client.get("/api/trades", params={"direction": "long"})).json()
        shorts = (await client.get("/api/trades", params={"direction": "short"})).json()
        bad = await client.get("/api/trades", params={"direction": "sideways"})
    assert [trade["id"] for trade in longs] == ["333", "111"]
    assert [trade["id"] for trade in shorts] == ["222"]
    assert bad.status_code == 422


async def test_trades_outcome_filter(test_db: MongoDatabase) -> None:
    repo = TradeLifecycleRepository(test_db)
    await _seed_trio(repo)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        wins = (await client.get("/api/trades", params={"outcome": "win"})).json()
        bad = await client.get("/api/trades", params={"outcome": "bogus"})
    assert [trade["id"] for trade in wins] == ["111"]
    assert bad.status_code == 422


async def test_trades_session_filter(test_db: MongoDatabase) -> None:
    repo = TradeLifecycleRepository(test_db)
    await _seed_trio(repo)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        london = (await client.get("/api/trades", params={"session": "london"})).json()
        bad = await client.get("/api/trades", params={"session": "tokyo"})
        unknown = await client.get("/api/trades", params={"session": "unknown"})
    assert [trade["id"] for trade in london] == ["111"]
    assert bad.status_code == 422
    assert unknown.status_code == 422


async def test_trades_combined_filters_and_window(test_db: MongoDatabase) -> None:
    repo = TradeLifecycleRepository(test_db)
    await _seed_trio(repo)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        combined = (
            await client.get("/api/trades", params={"direction": "long", "outcome": "win"})
        ).json()
        windowed = (
            await client.get(
                "/api/trades",
                params={"from": OPENED_AT + 1_500, "to": OPENED_AT + 2_500},
            )
        ).json()
        limited = (await client.get("/api/trades", params={"limit": 2})).json()
        over_cap = await client.get("/api/trades", params={"limit": 201})
    assert [trade["id"] for trade in combined] == ["111"]
    assert [trade["id"] for trade in windowed] == ["222"]
    assert [trade["id"] for trade in limited] == ["333", "222"]
    assert over_cap.status_code == 422


# ---------------------------------------------------------------------------
# Unknown-session passthrough + DB failure
# ---------------------------------------------------------------------------


async def test_trades_unknown_session_passthrough(test_db: MongoDatabase) -> None:
    repo = TradeLifecycleRepository(test_db)
    await _close_ticket(
        repo,
        "555",
        session="unknown",
        externally_opened=True,
        closed_at_ms=OPENED_AT + 1_000,
    )
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        body = (await client.get("/api/trades")).json()
    assert len(body) == 1
    assert body[0]["id"] == "555"
    assert body[0]["session"] == "unknown"


async def test_trades_db_failure_is_503(
    test_db: MongoDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _boom(self: Any, **kwargs: Any) -> Any:
        raise PyMongoError("store down")

    monkeypatch.setattr(TradeLifecycleRepository, "list_closed", _boom)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.get("/api/trades")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "broker_unavailable"


# ---------------------------------------------------------------------------
# Review M8: limit edges, validation gaps, legacy rows, app wiring
# ---------------------------------------------------------------------------


async def test_trades_default_limit_returns_newest_50(test_db: MongoDatabase) -> None:
    await test_db[TRADES].insert_many([_raw_closed(i) for i in range(55)])
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        body = (await client.get("/api/trades")).json()
    assert len(body) == 50
    assert body[0]["id"] == "bulk-54"


async def test_trades_max_limit_returns_200(test_db: MongoDatabase) -> None:
    await test_db[TRADES].insert_many([_raw_closed(i) for i in range(205)])
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        body = (await client.get("/api/trades", params={"limit": 200})).json()
    assert len(body) == 200
    assert body[0]["id"] == "bulk-204"


async def test_trades_nonpositive_limit_is_422(test_db: MongoDatabase) -> None:
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        zero = await client.get("/api/trades", params={"limit": 0})
        negative = await client.get("/api/trades", params={"limit": -3})
    assert zero.status_code == 422
    assert negative.status_code == 422


async def test_trades_inverted_window_returns_empty(test_db: MongoDatabase) -> None:
    repo = TradeLifecycleRepository(test_db)
    await _seed_trio(repo)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        params = {"from": OPENED_AT + 3_000, "to": OPENED_AT + 1_000}
        body = (await client.get("/api/trades", params=params)).json()
    assert body == []


async def test_trades_tampered_token_is_401(test_db: MongoDatabase) -> None:
    app, auth = _app_for(test_db)
    bad = auth[:-1] + ("A" if auth.endswith("B") else "B")
    async with _client(app, bad) as client:
        response = await client.get("/api/trades")
    assert response.status_code == 401


async def test_trades_legacy_row_falls_back_to_object_id(test_db: MongoDatabase) -> None:
    legacy = _raw_closed(0)
    del legacy["ticket"]
    inserted = await test_db[TRADES].insert_one(legacy)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        body = (await client.get("/api/trades")).json()
    assert body[0]["id"] == str(inserted.inserted_id)
    assert body[0]["ticket"] is None


async def test_trades_non_numeric_amounts_coerce_to_zero(test_db: MongoDatabase) -> None:
    doc = _raw_closed(0)
    doc.update({"lots": "heavy", "entry": "high", "pnl": "much"})
    await test_db[TRADES].insert_one(doc)
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        body = (await client.get("/api/trades")).json()
    assert (body[0]["lots"], body[0]["entry"], body[0]["pnl"]) == (0.0, 0.0, 0.0)


def test_trades_router_registered_on_app() -> None:
    app = create_app(_settings())
    assert str(app.url_path_for("list_trades")) == "/api/trades"
