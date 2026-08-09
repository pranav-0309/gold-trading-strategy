"""Tests for LiveExecutor pre-flight checks."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from mrg.live.executor import LiveExecutor, PreFlightResult
from mrg.models import LiveOrder, Position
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
def executor(db_session):
    from mrg.config import get_settings
    from mrg.data.oanda_client import OandaClient
    oanda = OandaClient(api_key="k", account_id="101-001-X-001",
                        base_url="https://example.test/v20")
    return LiveExecutor(db=db_session, oanda=oanda, settings=get_settings())


def test_preflight_kill_switch_on_rejects_silently(executor: LiveExecutor) -> None:
    set_setting(executor.db, "kill_switch_state", "ON")
    result = _run(executor.pre_flight_checks(instrument="XAU_USD", units=5))

    assert result.ok is False
    assert result.reason == "kill_switch_on"


def test_preflight_max_units_cap_rejects(executor: LiveExecutor) -> None:
    set_setting(executor.db, "kill_switch_state", "OFF")
    set_setting(executor.db, "max_units_cap", "5")
    set_setting(executor.db, "shadow_mode", "false")
    executor.db.add(Position(
        id="p1", opened_at=_now_iso(), closed_at=None,
        side="LONG", original_units=4, remaining_units=4,
        entry_price=2000.0, exit_price=None, initial_stop=1990.0, current_stop=1990.0,
        trim_count=0, realized_pnl=None, regime_at_entry="BULL", regime_at_exit=None,
        run_id=None, mode="live", oanda_order_id=None,
    ))
    executor.db.commit()

    result = _run(executor.pre_flight_checks(instrument="XAU_USD", units=5))

    assert result.ok is False
    assert result.reason == "max_units_cap"


def test_preflight_duplicate_order_rejects_silently(executor: LiveExecutor) -> None:
    set_setting(executor.db, "kill_switch_state", "OFF")
    set_setting(executor.db, "max_units_cap", "100")
    set_setting(executor.db, "shadow_mode", "false")
    executor.db.add(LiveOrder(
        id="dup-1", pending_fill_id=None, instrument="XAU_USD",
        side="LONG", type="ENTRY", units=5,
        expected_fill_price=2000.0, actual_fill_price=None,
        oanda_order_id=None, oanda_trade_id=None, status="SUBMITTED",
        placed_at=None, fill_ts=None, error_message=None, created_at=_now_iso(),
    ))
    executor.db.commit()

    result = _run(executor.pre_flight_checks(instrument="XAU_USD", units=5))

    assert result.ok is False
    assert result.reason == "duplicate_order"


def test_preflight_clean_state_passes(executor: LiveExecutor) -> None:
    set_setting(executor.db, "kill_switch_state", "OFF")
    set_setting(executor.db, "max_units_cap", "100")
    set_setting(executor.db, "shadow_mode", "false")

    result = _run(executor.pre_flight_checks(instrument="XAU_USD", units=5))

    assert result.ok is True
