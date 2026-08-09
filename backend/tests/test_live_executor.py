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


def test_place_pending_fill_entry_full_flow(executor: LiveExecutor, db_session) -> None:
    import httpx
    import respx
    from mrg.models import PendingFill
    set_setting(db_session, "kill_switch_state", "OFF")
    set_setting(db_session, "max_units_cap", "100")
    set_setting(db_session, "shadow_mode", "false")

    pf = PendingFill(
        id="pf-1", schedule_ts="2026-08-07T12:00:00Z",
        candle_id="2026-08-07T12:00:00Z",
        side="LONG", type="ENTRY", units=5, expected_fill_price=2000.0,
        parent_position_id=None, parent_signal_id=None,
        created_at=_now_iso(), fired_at=None,
    )
    db_session.add(pf)
    db_session.commit()

    with respx.mock(base_url="https://example.test") as mock:
        mock.post("/v20/accounts/101-001-X-001/orders").mock(
            return_value=httpx.Response(
                201,
                json={
                    "orderCreateTransaction": {"id": "1001"},
                    "orderFillTransaction": {"id": "2001", "units": "5", "price": "2000.50"},
                },
            )
        )
        live_order = _run(executor.place_pending_fill(pf))

    assert live_order.status == "FILLED"
    assert live_order.actual_fill_price == 2000.50
    assert live_order.oanda_order_id == "1001"
    assert live_order.oanda_trade_id == "2001"
    assert pf.fired_at is not None


def test_place_pending_fill_oanda_4xx_marks_rejected_no_retry(
    executor: LiveExecutor, db_session
) -> None:
    import httpx
    import respx
    from mrg.models import PendingFill
    set_setting(db_session, "kill_switch_state", "OFF")
    set_setting(db_session, "max_units_cap", "100")
    set_setting(db_session, "shadow_mode", "false")

    pf = PendingFill(
        id="pf-2", schedule_ts="2026-08-07T12:00:00Z",
        candle_id="2026-08-07T12:00:00Z",
        side="LONG", type="ENTRY", units=5, expected_fill_price=2000.0,
        parent_position_id=None, parent_signal_id=None,
        created_at=_now_iso(), fired_at=None,
    )
    db_session.add(pf)
    db_session.commit()

    with respx.mock(base_url="https://example.test") as mock:
        mock.post("/v20/accounts/101-001-X-001/orders").mock(
            return_value=httpx.Response(400, json={"errorMessage": "INSUFFICIENT_MARGIN"})
        )
        live_order = _run(executor.place_pending_fill(pf))

    assert live_order.status == "REJECTED"
    assert "INSUFFICIENT_MARGIN" in (live_order.error_message or "")
    assert pf.fired_at is not None
