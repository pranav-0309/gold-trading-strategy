"""Route tests for ``GET /api/history`` cursor pagination.

The router is mounted on a throwaway app with ``get_context`` overridden to a
stub exposing only what the route touches (``settings``, ``ohlc``); bearer auth
runs for real via :func:`issue_token`, so the 401 path is exercised. Bars are
seeded through the real :class:`OhlcRepository` upsert path, so the assertions
below cover the full routes → repo read path. No network, no live MT5;
``test_db`` (real Mongo, skipped when unreachable) stores the bars.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
from fastapi import FastAPI

from app.api.auth import issue_token
from app.api.deps import get_context
from app.api.errors import register_error_handlers
from app.api.routes_history import router
from app.broker.base import Bar
from app.db.client import MongoDatabase
from app.db.repositories import OhlcRepository
from app.settings import Settings

GOLD = "XAUUSD-VIP"


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        dashboard_username="operator",
        dashboard_password="s3cret",
        dashboard_token_secret="unit-test-secret",
        mt5_symbol_gold=GOLD,
    )


def _app_for(test_db: MongoDatabase) -> tuple[FastAPI, str]:
    """Mount the router with a stub context; return (app, auth header)."""
    settings = _settings()
    stub = SimpleNamespace(settings=settings, ohlc=OhlcRepository(test_db))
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


def _bar(time: int) -> Bar:
    return Bar(time=time, open=2000.0, high=2001.0, low=1999.0, close=2000.5, volume=7)


async def _seed(repo: OhlcRepository, times: list[int]) -> None:
    await repo.upsert_bars(GOLD, "M5", [_bar(t) for t in times])


async def test_history_latest_without_before_is_newest_oldest_first(
    test_db: MongoDatabase,
) -> None:
    await _seed(OhlcRepository(test_db), [0, 300, 600, 900, 1200])
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.get("/api/history", params={"timeframe": "M5", "limit": 3})
    assert response.status_code == 200
    assert [bar["time"] for bar in response.json()] == [600, 900, 1200]


async def test_history_page_two_ends_where_page_one_begins(
    test_db: MongoDatabase,
) -> None:
    await _seed(OhlcRepository(test_db), [0, 300, 600, 900, 1200])
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        page1 = (
            await client.get("/api/history", params={"timeframe": "M5", "limit": 3})
        ).json()
        page2_response = await client.get(
            "/api/history",
            params={"timeframe": "M5", "limit": 3, "before": page1[0]["time"]},
        )
    assert page2_response.status_code == 200
    page2 = page2_response.json()
    assert [bar["time"] for bar in page2] == [0, 300]
    # No overlap, no gap: page 2 ends exactly where page 1 begins.
    assert page2[-1]["time"] < page1[0]["time"]
    assert {bar["time"] for bar in page1}.isdisjoint({bar["time"] for bar in page2})
    assert sorted(
        [bar["time"] for bar in page1] + [bar["time"] for bar in page2]
    ) == [0, 300, 600, 900, 1200]


async def test_history_before_older_than_all_returns_empty(
    test_db: MongoDatabase,
) -> None:
    await _seed(OhlcRepository(test_db), [300, 600, 900])
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.get(
            "/api/history", params={"timeframe": "M5", "before": 300}
        )
    assert response.status_code == 200
    assert response.json() == []


async def test_history_invalid_before_is_422(test_db: MongoDatabase) -> None:
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        zero = await client.get("/api/history", params={"before": 0})
        negative = await client.get("/api/history", params={"before": -5})
    assert zero.status_code == 422
    assert negative.status_code == 422


async def test_history_requires_auth(test_db: MongoDatabase) -> None:
    app, _ = _app_for(test_db)
    async with _client(app, None) as client:
        response = await client.get("/api/history")
    assert response.status_code == 401


async def test_history_meta_returns_count_and_bounds(
    test_db: MongoDatabase,
) -> None:
    await _seed(OhlcRepository(test_db), [0, 300, 600, 900, 1200])
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.get("/api/history/meta", params={"timeframe": "M5"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["symbol"] == GOLD
    assert payload["timeframe"] == "M5"
    assert payload["count"] >= 0
    assert payload["count"] == 5
    assert payload["oldest"] <= payload["newest"]
    assert payload["oldest"] == 0
    assert payload["newest"] == 1200


async def test_history_meta_empty_returns_null_bounds(
    test_db: MongoDatabase,
) -> None:
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        response = await client.get("/api/history/meta", params={"timeframe": "M5"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 0
    assert payload["oldest"] is None
    assert payload["newest"] is None


async def test_history_meta_invalid_timeframe_is_422(
    test_db: MongoDatabase,
) -> None:
    app, auth = _app_for(test_db)
    async with _client(app, auth) as client:
        m1 = await client.get("/api/history/meta", params={"timeframe": "M1"})
        m30 = await client.get("/api/history/meta", params={"timeframe": "M30"})
    assert m1.status_code == 422
    assert m30.status_code == 422


async def test_history_meta_requires_auth(test_db: MongoDatabase) -> None:
    app, _ = _app_for(test_db)
    async with _client(app, None) as client:
        response = await client.get("/api/history/meta")
    assert response.status_code == 401
