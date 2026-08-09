"""Tests for /api/alerts/* and /api/audit endpoints."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from mrg.alerts.telegram import MessageSentResult
from mrg.main import app
from mrg.models import AuditLog
from mrg.settings import set_setting_no_audit


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def auth_headers() -> dict[str, str]:
    import base64
    token = base64.b64encode(b"tester:secret123").decode()
    return {"Authorization": f"Basic {token}"}


def test_status_returns_unconfigured(client, auth_headers) -> None:
    r = client.get("/api/alerts/status", headers=auth_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is True
    assert body["chat_id"] == ""
    assert body["bot_token_configured"] is False


def test_status_returns_configured(client, auth_headers, db_session) -> None:
    set_setting_no_audit(db_session, "telegram_chat_id", "12345")
    set_setting_no_audit(db_session, "telegram_chat_id_discovered_at", "2026-08-09T01:00:00Z")
    db_session.commit()
    r = client.get("/api/alerts/status", headers=auth_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["chat_id"] == "12345"
    assert body["chat_id_discovered_at"] == "2026-08-09T01:00:00Z"


def test_test_returns_no_chat_id_when_unconfigured(client, auth_headers) -> None:
    r = client.post("/api/alerts/test", headers=auth_headers, json={})
    assert r.status_code == 200
    assert r.json()["status"] == "NO_CHAT_ID"


def test_test_sends_message_when_configured(client, auth_headers, db_session) -> None:
    set_setting_no_audit(db_session, "telegram_chat_id", "12345")
    db_session.commit()
    mock_send = AsyncMock(return_value=MessageSentResult(message_id=99, chat_id="12345"))
    with patch("mrg.alerts.dispatcher._bot") as mock_bot:
        mock_bot.send_message = mock_send
        r = client.post("/api/alerts/test", headers=auth_headers, json={})
    assert r.status_code == 200
    assert r.json()["status"] == "OK"
    assert r.json()["message_id"] == 99


def test_discover_returns_no_updates(client, auth_headers) -> None:
    with patch("mrg.alerts.dispatcher._bot") as mock_bot:
        mock_bot.get_updates = AsyncMock(return_value=[])
        r = client.post("/api/alerts/discover", headers=auth_headers, json={})
    assert r.status_code == 200
    body = r.json()
    assert body["chat_id"] == ""
    assert body["error"] == "no_updates"


def test_discover_persists_chat_id(client, auth_headers, db_session) -> None:
    set_setting_no_audit(db_session, "telegram_chat_id", "old_chat_id")
    db_session.commit()
    updates = [{"update_id": 100, "message": {"chat": {"id": 99999}, "text": "hi"}}]
    with patch("mrg.alerts.dispatcher._bot") as mock_bot:
        mock_bot.get_updates = AsyncMock(return_value=updates)
        mock_bot.send_message = AsyncMock(return_value=MessageSentResult(message_id=1, chat_id="99999"))
        r = client.post("/api/alerts/discover", headers=auth_headers, json={})
    assert r.status_code == 200
    body = r.json()
    assert body["chat_id"] == "99999"
    assert body["sent_test"] is True


def test_audit_returns_rows(client, auth_headers, db_session) -> None:
    db_session.add(AuditLog(
        timestamp="2026-08-09T01:00:00Z",
        component="ALERTS",
        level="INFO",
        message="alert_sent:test",
        context_json=json.dumps({"k": "v"}),
    ))
    db_session.commit()
    r = client.get("/api/audit?component=ALERTS&limit=10", headers=auth_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] >= 1
    assert any(row["component"] == "ALERTS" for row in body["rows"])


def test_audit_filters_by_level(client, auth_headers, db_session) -> None:
    db_session.add(AuditLog(
        timestamp="2026-08-09T02:00:00Z",
        component="ALERTS",
        level="ERROR",
        message="alert_failed:auth_error",
        context_json=None,
    ))
    db_session.commit()
    r = client.get("/api/audit?level=ERROR", headers=auth_headers)
    assert r.status_code == 200
    body = r.json()
    assert all(row["level"] == "ERROR" for row in body["rows"])
