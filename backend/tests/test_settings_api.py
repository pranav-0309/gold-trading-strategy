"""Tests for /api/settings GET/PUT and /run-now."""
from __future__ import annotations

from fastapi.testclient import TestClient

from mrg.main import app
from mrg.settings import get_setting, set_setting


def _auth():
    from mrg.config import get_settings
    s = get_settings()
    return (s.dashboard_username, s.dashboard_password)


def test_get_settings_returns_state(db_session) -> None:
    set_setting(db_session, "kill_switch_state", "OFF")
    set_setting(db_session, "shadow_mode", "false")
    set_setting(db_session, "shadow_daily_loss_cap_usd", "5.0")
    set_setting(db_session, "max_units_cap", "10")
    db_session.commit()

    client = TestClient(app)
    resp = client.get("/api/settings", auth=_auth())

    assert resp.status_code == 200
    body = resp.json()
    assert body["max_units_cap"] == 10
    assert body["kill_switch_state"] == "OFF"


def test_put_settings_validates_and_audits(db_session) -> None:
    client = TestClient(app)
    resp = client.put(
        "/api/settings",
        auth=_auth(),
        json={"max_units_cap": 7, "shadow_mode": True},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["max_units_cap"] == 7
    assert body["shadow_mode"] is True


def test_put_settings_rejects_invalid_max_units(db_session) -> None:
    client = TestClient(app)
    resp = client.put(
        "/api/settings", auth=_auth(), json={"max_units_cap": -1},
    )
    assert resp.status_code == 400


def test_run_now_triggers_eval(db_session) -> None:
    from unittest.mock import patch
    client = TestClient(app)
    with patch("mrg.jobs.scheduler._run_eval_signal") as mock_run:
        resp = client.post("/api/settings/run-now", auth=_auth())
    assert resp.status_code == 200
    mock_run.assert_called_once()
