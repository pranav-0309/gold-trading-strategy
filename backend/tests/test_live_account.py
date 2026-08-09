"""Tests for live account info caching."""
from __future__ import annotations

import asyncio

import httpx
import respx

from mrg.live.account import fetch_and_cache_account


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_fetch_and_cache_account_writes_settings(db_session) -> None:
    from mrg.data.oanda_client import OandaClient
    from mrg.settings import get_setting
    oanda = OandaClient(api_key="k", account_id="101-001-X-001",
                        base_url="https://example.test/v20")

    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/v3/accounts/101-001-X-001").mock(
            return_value=httpx.Response(200, json={
                "account": {
                    "id": "101-001-X-001", "currency": "USD",
                    "balance": "100000.00", "marginUsed": "0.00",
                    "marginAvailable": "100000.00", "unrealizedPL": "0.00",
                    "tradeable": True,
                }
            })
        )
        _run(fetch_and_cache_account(db_session, oanda))

    assert get_setting(db_session, "live_account_balance") == "100000.0"
    assert get_setting(db_session, "live_account_margin_available") == "100000.0"
    assert get_setting(db_session, "live_account_tradeable") == "true"