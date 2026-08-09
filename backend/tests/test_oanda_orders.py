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


def test_cancel_order_returns_cancelled(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        mock.put("/v20/accounts/101-001-X-001/orders/1001/cancel").mock(
            return_value=httpx.Response(
                200,
                json={"orderCancelTransaction": {"id": "9001", "orderID": "1001"}},
            )
        )
        result = _run(oanda.cancel_order(order_id="1001"))

    assert result.status == "CANCELLED"
    assert result.order_id == "1001"


def test_modify_order_stop_loss_sends_new_price(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        route = mock.put("/v20/accounts/101-001-X-001/orders/1001").mock(
            return_value=httpx.Response(
                200,
                json={"orderCreateTransaction": {"id": "1001"}},
            )
        )
        _run(oanda.modify_order_stop_loss(order_id="1001", stop_loss_price=2395.0))

    body = json.loads(route.calls.last.request.content)
    assert body["order"]["stopLoss"]["price"] == "2395.0"


def test_close_position_with_all_units(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        route = mock.put("/v20/accounts/101-001-X-001/positions/XAU_USD/close").mock(
            return_value=httpx.Response(
                200,
                json={
                    "longOrderCreateTransaction": {"id": "3001", "units": "5"},
                    "longOrderFillTransaction": {"id": "4001", "units": "5", "price": "2390.00"},
                },
            )
        )
        result = _run(
            oanda.close_position(instrument="XAU_USD", side="LONG", units="ALL")
        )

    assert result.status == "FILLED"
    assert result.units == 5
    assert result.fill_price == 2390.00
    body = json.loads(route.calls.last.request.content)
    assert body == {"longUnits": "ALL"}


def test_get_order_returns_order_dict(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/accounts/101-001-X-001/orders/1001").mock(
            return_value=httpx.Response(
                200,
                json={"order": {"id": "1001", "state": "FILLED", "fillPrice": "2390.50"}},
            )
        )
        result = _run(oanda.get_order(order_id="1001"))

    assert result["order"]["state"] == "FILLED"


def test_get_pending_orders_returns_list(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/accounts/101-001-X-001/pendingOrders").mock(
            return_value=httpx.Response(
                200, json={"orders": [{"id": "1001"}, {"id": "1002"}]}
            )
        )
        result = _run(oanda.get_pending_orders())

    assert len(result) == 2


def test_get_trades_for_position_returns_trades(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/accounts/101-001-X-001/trades").mock(
            return_value=httpx.Response(
                200,
                json={"trades": [{"id": "5001", "stopLossOrder": {"price": "2380.0"}}]},
            )
        )
        result = _run(oanda.get_trades_for_position(instrument="XAU_USD"))

    assert len(result) == 1
    assert result[0]["stopLossOrder"]["price"] == "2380.0"
