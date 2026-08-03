"""Tests for the OANDA v20 client (with respx for HTTP mocking)."""

from __future__ import annotations

import httpx
import pytest
import respx

from mrg.config import get_settings
from mrg.data.errors import OandaAuthError, OandaRateLimitError
from mrg.data.oanda_client import OandaClient


def _client() -> OandaClient:
    s = get_settings()
    return OandaClient(api_key=s.oanda_api_key, account_id=s.oanda_account_id, base_url=s.oanda_base_url)


@respx.mock
@pytest.mark.asyncio
async def test_get_candles_parses_response() -> None:
    respx.get(
        "https://api-fxpractice.oanda.com/v3/instruments/XAU_USD/candles",
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "candles": [
                    {
                        "time": "2026-08-01T20:00:00.000000000Z",
                        "volume": 1234,
                        "mid": {"o": "2380.0", "h": "2385.0", "l": "2378.0", "c": "2383.5"},
                        "complete": True,
                    },
                    {
                        "time": "2026-08-02T00:00:00.000000000Z",
                        "volume": 999,
                        "mid": {"o": "2383.5", "h": "2388.0", "l": "2382.0", "c": "2386.0"},
                        "complete": True,
                    },
                ]
            },
        )
    )

    client = _client()
    candles = await client.get_candles("XAU_USD", "H4", count=2)
    assert len(candles) == 2
    assert candles[0].open == 2380.0
    assert candles[0].close == 2383.5
    assert candles[1].volume == 999


@respx.mock
@pytest.mark.asyncio
async def test_get_candles_always_uses_utc_alignment_params() -> None:
    route = respx.get("https://api-fxpractice.oanda.com/v3/instruments/XAU_USD/candles").mock(
        return_value=httpx.Response(200, json={"candles": []})
    )

    await _client().get_candles("XAU_USD", "H4", count=3)
    sent = route.calls.last.request
    qs = str(sent.url)
    assert "alignmentTimezone=UTC" in qs
    assert "dailyAlignment=0" in qs
    assert "smooth=false" in qs
    assert "count=3" in qs


@respx.mock
@pytest.mark.asyncio
async def test_get_account_maps_fields() -> None:
    respx.get("https://api-fxpractice.oanda.com/v3/accounts/101-001-1234567-001").mock(
        return_value=httpx.Response(
            200,
            json={
                "account": {
                    "id": "101-001-1234567-001",
                    "currency": "USD",
                    "balance": "100000.00",
                    "marginUsed": "50.00",
                    "marginAvailable": "99950.00",
                    "unrealizedPL": "12.50",
                }
            },
        )
    )
    account = await _client().get_account()
    assert account.balance == 100000.0
    assert account.unrealized_pnl == 12.5
    assert account.currency == "USD"


@respx.mock
@pytest.mark.asyncio
async def test_401_raises_typed_auth_error() -> None:
    respx.get("https://api-fxpractice.oanda.com/v3/accounts/101-001-1234567-001").mock(
        return_value=httpx.Response(401, text="unauthorized")
    )
    with pytest.raises(OandaAuthError):
        await _client().get_account()


@respx.mock
@pytest.mark.asyncio
async def test_429_raises_rate_limit_error() -> None:
    respx.get("https://api-fxpractice.oanda.com/v3/accounts/101-001-1234567-001").mock(
        return_value=httpx.Response(429, text="too many requests")
    )
    with pytest.raises(OandaRateLimitError):
        await _client().get_account()


@respx.mock
@pytest.mark.asyncio
async def test_500_retries_then_raises() -> None:
    respx.get("https://api-fxpractice.oanda.com/v3/accounts/101-001-1234567-001").mock(
        return_value=httpx.Response(500, text="oops")
    )
    from mrg.data.errors import OandaServerError

    with pytest.raises(OandaServerError):
        await _client().get_account()
