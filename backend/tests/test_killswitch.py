"""Tests for kill switch pull/reset/state."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
import respx

from mrg.live.killswitch import (
    get_kill_switch_state,
    pull_kill_switch,
    reset_kill_switch,
)
from mrg.models import AuditLog, Position
from mrg.settings import set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture
def oanda():
    from mrg.data.oanda_client import OandaClient
    return OandaClient(api_key="k", account_id="101-001-1234567-001",
                       base_url="https://example.test/v20")


def test_get_kill_switch_state_defaults_off(db_session) -> None:
    assert get_kill_switch_state(db_session) == "OFF"


def test_pull_kill_switch_closes_all_oanda_positions(db_session, oanda) -> None:
    set_setting(db_session, "shadow_mode", "false")
    db_session.add(Position(
        id="p1", opened_at=_now_iso(), closed_at=None,
        side="LONG", original_units=5, remaining_units=5,
        entry_price=2000.0, exit_price=None, initial_stop=1990.0, current_stop=1990.0,
        trim_count=0, realized_pnl=None, regime_at_entry="BULL", regime_at_exit=None,
        run_id=None, mode="live", oanda_order_id=None,
    ))
    db_session.commit()

    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/v3/accounts/101-001-1234567-001/positions").mock(
            return_value=httpx.Response(200, json={
                "positions": [{
                    "instrument": "XAU_USD",
                    "long": {"units": "5", "averagePrice": "2000.0", "unrealizedPL": "0"},
                    "short": {"units": "0", "averagePrice": "0", "unrealizedPL": "0"},
                }]
            })
        )
        mock.put("/v20/accounts/101-001-1234567-001/positions/XAU_USD/close").mock(
            return_value=httpx.Response(200, json={
                "longOrderCreateTransaction": {"id": "9001", "units": "5"},
                "longOrderFillTransaction": {"id": "9002", "units": "5", "price": "2001.0"},
            })
        )
        mock.get("/v20/accounts/101-001-1234567-001/pendingOrders").mock(
            return_value=httpx.Response(200, json={"orders": []})
        )
        result = _run(pull_kill_switch(db_session, oanda))

    assert result.closed_positions == 1
    assert get_kill_switch_state(db_session) == "ON"
    db_session.expire_all()
    pos = db_session.query(Position).filter_by(id="p1").first()
    assert pos.closed_at is not None
    crit = db_session.query(AuditLog).filter(
        AuditLog.component == "LIVE", AuditLog.level == "CRITICAL"
    ).first()
    assert crit is not None


def test_reset_kill_switch_sets_state_off(db_session) -> None:
    set_setting(db_session, "kill_switch_state", "ON")
    _run(reset_kill_switch(db_session))
    assert get_kill_switch_state(db_session) == "OFF"
