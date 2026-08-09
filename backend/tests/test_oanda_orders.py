"""Tests for OandaClient order methods."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from mrg.data.errors import OandaOrderError
from mrg.data.oanda_client import OandaClient, OandaOrderResult


@pytest.fixture
def oanda() -> OandaClient:
    return OandaClient(api_key="k", account_id="101-001-X-001",
                       base_url="https://example.test/v20")


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_place_order_sends_idempotency_key_in_client_extensions(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        route = mock.post("/v20/accounts/101-001-X-001/orders").mock(
            return_value=httpx.Response(
                201,
                json={
                    "orderCreateTransaction": {"id": "1001"},
                    "orderFillTransaction": {"id": "2001", "units": "5", "price": "2390.50"},
                },
            )
        )
        result = _run(
            oanda.place_order(
                instrument="XAU_USD", units=5, side="LONG",
                idempotency_key="abc-123", stop_loss_price=2380.0,
            )
        )

    assert isinstance(result, OandaOrderResult)
    assert result.status == "FILLED"
    assert result.order_id == "1001"
    assert result.trade_id == "2001"
    assert result.units == 5
    assert result.fill_price == 2390.50
    body = json.loads(route.calls.last.request.content)
    assert body["order"]["clientExtensions"]["id"] == "abc-123"


def test_place_order_4xx_raises_oanda_order_error(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        mock.post("/v20/accounts/101-001-X-001/orders").mock(
            return_value=httpx.Response(400, json={"errorMessage": "INSUFFICIENT_MARGIN"})
        )
        with pytest.raises(OandaOrderError):
            _run(
                oanda.place_order(
                    instrument="XAU_USD", units=5, side="LONG",
                    idempotency_key="abc-123", stop_loss_price=None,
                )
            )
