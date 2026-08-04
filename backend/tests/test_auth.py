"""Tests for the auth module: env-var basic auth + login round-trip."""

from __future__ import annotations

import base64

import pytest
from fastapi import HTTPException


def test_basic_auth_accepts_correct_creds() -> None:
    from mrg.auth import require_basic_auth

    creds = type("C", (), {"username": "tester", "password": "secret123"})()
    assert require_basic_auth(creds) == "tester"


def test_basic_auth_rejects_wrong_creds() -> None:
    from mrg.auth import require_basic_auth

    creds = type("C", (), {"username": "tester", "password": "WRONG"})()
    with pytest.raises(HTTPException) as ei:
        require_basic_auth(creds)
    assert ei.value.status_code == 401


def test_basic_auth_rejects_missing_header() -> None:
    from mrg.auth import require_basic_auth

    with pytest.raises(HTTPException) as ei:
        require_basic_auth(None)
    assert ei.value.status_code == 401


def test_encode_basic_format() -> None:
    from mrg.auth import encode_basic

    header = encode_basic("u", "p")
    expected = base64.b64encode(b"u:p").decode()
    assert header == f"Basic {expected}"


# --- Phase 2: require_auth middleware tests (cookie + Basic fallback) ---


def _basic(u: str, p: str) -> str:
    raw = f"{u}:{p}".encode()
    return "Basic " + base64.b64encode(raw).decode()


@pytest.fixture
def settings():
    from mrg.config import get_settings

    return get_settings()


def test_basic_auth_valid(app_with_db, settings) -> None:
    from fastapi import Depends
    from fastapi.testclient import TestClient

    from mrg.auth import require_auth

    app = app_with_db

    @app.get("/_test")
    async def _t(user: str = Depends(require_auth)):
        return {"user": user}

    client = TestClient(app)
    r = client.get(
        "/_test",
        headers={
            "Authorization": _basic(settings.dashboard_username, settings.dashboard_password)
        },
    )
    assert r.status_code == 200
    assert r.json() == {"user": settings.dashboard_username}


def test_basic_auth_invalid(app_with_db) -> None:
    from fastapi import Depends
    from fastapi.testclient import TestClient

    from mrg.auth import require_auth

    app = app_with_db

    @app.get("/_test")
    async def _t(user: str = Depends(require_auth)):
        return {"user": user}

    client = TestClient(app)
    r = client.get("/_test", headers={"Authorization": _basic("wrong", "wrong")})
    assert r.status_code == 401


def test_cookie_auth_valid(app_with_db, db_session, settings) -> None:
    from fastapi import Depends
    from fastapi.testclient import TestClient

    from mrg.auth import require_auth
    from mrg.models import UserSession

    db_session.add(
        UserSession(
            id="abc123",
            username=settings.dashboard_username,
            expires_at="2099-01-01T00:00:00Z",
            created_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z",
        )
    )
    db_session.commit()

    app = app_with_db

    @app.get("/_test")
    async def _t(user: str = Depends(require_auth)):
        return {"user": user}

    client = TestClient(app)
    r = client.get("/_test", cookies={"mrg_session": "abc123"})
    assert r.status_code == 200


def test_cookie_expired(app_with_db, db_session, settings) -> None:
    from fastapi import Depends
    from fastapi.testclient import TestClient

    from mrg.auth import require_auth
    from mrg.models import UserSession

    db_session.add(
        UserSession(
            id="expired",
            username=settings.dashboard_username,
            expires_at="2020-01-01T00:00:00Z",
            created_at="2020-01-01T00:00:00Z",
            last_seen_at="2020-01-01T00:00:00Z",
        )
    )
    db_session.commit()

    app = app_with_db

    @app.get("/_test")
    async def _t(user: str = Depends(require_auth)):
        return {"user": user}

    client = TestClient(app)
    r = client.get("/_test", cookies={"mrg_session": "expired"})
    assert r.status_code == 401


def test_no_auth_returns_401(app_with_db) -> None:
    from fastapi import Depends
    from fastapi.testclient import TestClient

    from mrg.auth import require_auth

    app = app_with_db

    @app.get("/_test")
    async def _t(user: str = Depends(require_auth)):
        return {"user": user}

    client = TestClient(app)
    r = client.get("/_test")
    assert r.status_code == 401


# --- Phase 2 Task 5: cookie session auth endpoints ---


def test_login_returns_204_and_sets_cookie(app_with_db, settings) -> None:
    from fastapi.testclient import TestClient

    from mrg.api.auth import router as auth_router

    app = app_with_db
    app.include_router(auth_router)
    client = TestClient(app)
    r = client.post(
        "/api/auth/login",
        data={"username": settings.dashboard_username, "password": settings.dashboard_password},
    )
    assert r.status_code == 204
    assert "mrg_session" in r.cookies


def test_login_invalid(app_with_db) -> None:
    from fastapi.testclient import TestClient

    from mrg.api.auth import router as auth_router

    app = app_with_db
    app.include_router(auth_router)
    client = TestClient(app)
    r = client.post(
        "/api/auth/login", data={"username": "wrong", "password": "wrong"}
    )
    assert r.status_code == 401


def test_logout_clears_session(app_with_db, db_session) -> None:
    from fastapi.testclient import TestClient

    from mrg.api.auth import router as auth_router
    from mrg.models import UserSession

    db_session.add(
        UserSession(
            id="to_delete",
            username="u",
            expires_at="2099-01-01T00:00:00Z",
            created_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z",
        )
    )
    db_session.commit()

    app = app_with_db
    app.include_router(auth_router)
    client = TestClient(app)
    r = client.post("/api/auth/logout", cookies={"mrg_session": "to_delete"})
    assert r.status_code == 204

    remaining = db_session.query(UserSession).filter_by(id="to_delete").first()
    assert remaining is None


def test_me_returns_200(app_with_db, db_session, settings) -> None:
    from fastapi.testclient import TestClient

    from mrg.api.auth import router as auth_router
    from mrg.models import UserSession

    db_session.add(
        UserSession(
            id="me_test",
            username=settings.dashboard_username,
            expires_at="2099-01-01T00:00:00Z",
            created_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z",
        )
    )
    db_session.commit()

    app = app_with_db
    app.include_router(auth_router)
    client = TestClient(app)
    r = client.get("/api/auth/me", cookies={"mrg_session": "me_test"})
    assert r.status_code == 200
    assert r.json()["username"] == settings.dashboard_username
