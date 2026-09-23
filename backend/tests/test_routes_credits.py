"""Route + service tests for ``GET /api/ai-credits``.

The router is mounted on a throwaway app with ``get_context`` overridden to a
stub exposing only ``settings``; bearer auth runs for real via
:func:`issue_token`, so the 401 path is exercised. ``CreditsService.fetch`` is
monkeypatched for the route tests (no network); the parsing path is covered by
a service-level test driven through :class:`httpx.MockTransport`. The upstream
is decimal strings, so the coercion assertions matter.

Auth failure is the only non-200: every upstream condition degrades to a 200
body with ``source="missing"`` and an ``error`` — never a 503.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.api.auth import issue_token
from app.api.deps import get_context
from app.api.errors import register_error_handlers
from app.api.routes_costs import router
from app.services.credits import AiCredits, CreditsService
from app.settings import Settings


def _settings(
    *, ai_gateway_api_key: str | None = "vck_test", openrouter_api_key: str | None = None
) -> Settings:
    return Settings(
        _env_file=None,
        dashboard_username="operator",
        dashboard_password="s3cret",
        dashboard_token_secret="unit-test-secret",
        mt5_symbol_gold="XAUUSD-VIP",
        ai_gateway_api_key=ai_gateway_api_key,
        openrouter_api_key=openrouter_api_key,
    )


def _app_for(settings: Settings) -> tuple[FastAPI, str]:
    """Mount the router with a stub context; return (app, auth header)."""
    stub = SimpleNamespace(settings=settings)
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


def _fetch_returning(result: AiCredits) -> Any:
    async def _fetch(self: CreditsService) -> AiCredits:
        return result

    return _fetch


# ---------------------------------------------------------------------------
# Route: auth + response shape
# ---------------------------------------------------------------------------


async def test_ai_credits_require_auth() -> None:
    app, _ = _app_for(_settings())
    async with _client(app, None) as client:
        response = await client.get("/api/ai-credits")
    assert response.status_code == 401


async def test_ai_credits_returns_parsed_balance(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        CreditsService,
        "fetch",
        _fetch_returning(AiCredits(balance=95.5, total_used=4.5, source="gateway")),
    )
    app, auth = _app_for(_settings())
    async with _client(app, auth) as client:
        response = await client.get("/api/ai-credits")
    assert response.status_code == 200
    assert response.json() == {
        "balance": 95.5,
        "totalUsed": 4.5,
        "source": "gateway",
        "error": None,
    }


async def test_ai_credits_degraded_when_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        CreditsService,
        "fetch",
        _fetch_returning(AiCredits(0.0, 0.0, source="missing", error="gateway unreachable")),
    )
    app, auth = _app_for(_settings())
    async with _client(app, auth) as client:
        response = await client.get("/api/ai-credits")
    assert response.status_code == 200
    assert response.json()["source"] == "missing"
    assert response.json()["error"] == "gateway unreachable"


# ---------------------------------------------------------------------------
# Service: real parsing path
# ---------------------------------------------------------------------------


async def test_ai_credits_parses_string_decimals() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer vck_test"
        return httpx.Response(200, json={"balance": "95.50", "total_used": "4.50"})

    service = CreditsService(_settings(), transport=httpx.MockTransport(handler))
    result = await service.fetch()
    assert result == AiCredits(balance=95.5, total_used=4.5, source="gateway")


async def test_ai_credits_no_key_is_degraded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("network must not be touched without a key")

    service = CreditsService(
        _settings(ai_gateway_api_key=None), transport=httpx.MockTransport(handler)
    )
    result = await service.fetch()
    assert result.source == "missing"
    assert result.balance == 0.0
    assert result.total_used == 0.0
    assert result.error == "no API key configured"
