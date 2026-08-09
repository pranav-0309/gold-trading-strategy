"""Tests for /api/live/* endpoints."""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from mrg.main import app
from mrg.models import Position
from mrg.settings import set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _auth():
    from mrg.config import get_settings
    s = get_settings()
    return (s.dashboard_username, s.dashboard_password)


def test_get_live_account_returns_cached_values(db_session) -> None:
    set_setting(db_session, "live_account_balance", "100000.0")
    set_setting(db_session, "live_account_margin_available", "95000.0")
    set_setting(db_session, "live_account_unrealized_pnl", "500.0")
    set_setting(db_session, "live_account_currency", "USD")
    set_setting(db_session, "live_account_tradeable", "true")
    db_session.commit()

    client = TestClient(app)
    resp = client.get("/api/live/account", auth=_auth())

    assert resp.status_code == 200
    body = resp.json()
    assert body["balance"] == 100000.0
    assert body["margin_available"] == 95000.0


def test_get_live_positions_returns_live_only(db_session) -> None:
    db_session.add(Position(
        id="live-1", opened_at=_now_iso(), closed_at=None,
        side="LONG", original_units=5, remaining_units=5,
        entry_price=2000.0, exit_price=None, initial_stop=1990.0, current_stop=1990.0,
        trim_count=0, realized_pnl=None, regime_at_entry="BULL", regime_at_exit=None,
        run_id=None, mode="live", oanda_order_id="2001",
    ))
    db_session.add(Position(
        id="paper-1", opened_at=_now_iso(), closed_at=None,
        side="LONG", original_units=5, remaining_units=5,
        entry_price=2000.0, exit_price=None, initial_stop=1990.0, current_stop=1990.0,
        trim_count=0, realized_pnl=None, regime_at_entry="BULL", regime_at_exit=None,
        run_id=None, mode="paper", oanda_order_id=None,
    ))
    db_session.commit()

    client = TestClient(app)
    resp = client.get("/api/live/positions", auth=_auth())

    assert resp.status_code == 200
    body = resp.json()
    assert len(body["positions"]) == 1
    assert body["positions"][0]["id"] == "live-1"


def test_get_daily_pnl_returns_breakdown(db_session) -> None:
    set_setting(db_session, "shadow_mode", "true")
    set_setting(db_session, "shadow_daily_loss_cap_usd", "5.0")
    db_session.commit()

    client = TestClient(app)
    resp = client.get("/api/live/daily-pnl", auth=_auth())

    assert resp.status_code == 200
    body = resp.json()
    assert body["shadow_cap_status"]["enabled"] is True
    assert body["shadow_cap_status"]["cap"] == 5.0