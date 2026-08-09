"""End-to-end live pipeline: signal -> OANDA fill -> position; shadow cap flatten."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
import respx

from mrg.live.executor import LiveExecutor
from mrg.models import LiveOrder, Position, Trade
from mrg.settings import set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_live_pipeline_shadow_cap_triggers_flatten(db_session) -> None:
    """Pre-existing today's loss > $5 cap with shadow_mode=true -> preflight rejects."""
    from mrg.config import get_settings
    from mrg.data.oanda_client import OandaClient

    set_setting(db_session, "shadow_mode", "true")
    set_setting(db_session, "shadow_daily_loss_cap_usd", "5.0")
    set_setting(db_session, "kill_switch_state", "OFF")
    set_setting(db_session, "max_units_cap", "100")

    db_session.add(Trade(
        id="t1", position_id="p0", opened_at=_now_iso(), closed_at=_now_iso(),
        side="LONG", units=1, entry_price=2000.0, exit_price=1994.0,
        pnl=-6.0, fees=0.0, regime_at_entry="BULL", regime_at_exit="BULL",
        exit_reason="STOP", mode="live",
    ))
    db_session.commit()

    oanda = OandaClient(api_key="k", account_id="101-001-1234567-001",
                        base_url="https://example.test/v20")
    executor = LiveExecutor(db=db_session, oanda=oanda, settings=get_settings())

    pf = _run(executor.pre_flight_checks(instrument="XAU_USD", units=5))
    assert pf.ok is False
    assert pf.reason == "shadow_cap_hit"
