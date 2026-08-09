"""Tests for the 5-min reconciliation job."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
import respx

from mrg.live.reconcile import reconcile_positions
from mrg.models import AuditLog, Position
from mrg.settings import get_setting, set_setting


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


def test_reconcile_clean_state_returns_no_mismatches(db_session, oanda) -> None:
    set_setting(db_session, "shadow_mode", "false")
    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/v3/accounts/101-001-1234567-001/positions").mock(
            return_value=httpx.Response(200, json={"positions": []})
        )
        result = _run(reconcile_positions(db_session, oanda))

    assert result.mismatches == []
    assert result.status == "OK"
    assert get_setting(db_session, "last_reconcile_status") == "OK"


def test_reconcile_oanda_only_inserts_local_and_logs_critical(db_session, oanda) -> None:
    set_setting(db_session, "shadow_mode", "false")
    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/v3/accounts/101-001-1234567-001/positions").mock(
            return_value=httpx.Response(200, json={
                "positions": [{
                    "instrument": "XAU_USD",
                    "long": {"units": "5", "averagePrice": "2000.50"},
                    "unrealizedPL": "100.0",
                }]
            })
        )
        result = _run(reconcile_positions(db_session, oanda))

    assert result.status == "CRITICAL"
    assert any(m["type"] == "oanda_only" for m in result.mismatches)
    pos = db_session.query(Position).filter(Position.mode == "live").first()
    assert pos is not None
    assert pos.mode == "live"
    crit = db_session.query(AuditLog).filter(AuditLog.level == "CRITICAL").first()
    assert crit is not None


def test_reconcile_local_only_marks_closed_at(db_session, oanda) -> None:
    from mrg.models import Candle
    set_setting(db_session, "shadow_mode", "false")
    candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-07T12:00:00Z",
        open=2000.0, high=2005.0, low=1995.0, close=2002.0, volume=1000,
    )
    db_session.add(candle)
    db_session.add(Position(
        id="local-1", opened_at=candle.timestamp, closed_at=None,
        side="LONG", original_units=5, remaining_units=5,
        entry_price=2000.0, exit_price=None, initial_stop=1990.0, current_stop=1990.0,
        trim_count=0, realized_pnl=None, regime_at_entry="BULL", regime_at_exit=None,
        run_id=None, mode="live", oanda_order_id=None,
    ))
    db_session.commit()

    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/v3/accounts/101-001-1234567-001/positions").mock(
            return_value=httpx.Response(200, json={"positions": []})
        )
        result = _run(reconcile_positions(db_session, oanda))

    assert result.status == "WARN"
    db_session.expire_all()
    pos = db_session.query(Position).filter_by(id="local-1").first()
    assert pos.closed_at is not None
