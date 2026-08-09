"""Async OANDA v20 REST client.

See module docstring in __init__.py for design notes.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from mrg.data.errors import (
    OandaAuthError,
    OandaError,
    OandaOrderError,
    OandaRateLimitError,
    OandaServerError,
)


@dataclass(frozen=True)
class OandaCandle:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass(frozen=True)
class OandaAccount:
    id: str
    currency: str
    balance: float
    margin_used: float
    margin_available: float
    unrealized_pnl: float
    tradeable: bool


@dataclass(frozen=True)
class OandaPosition:
    instrument: str
    units: float
    avg_price: float
    unrealized_pnl: float


@dataclass(frozen=True)
class OandaOrderResult:
    order_id: str
    trade_id: str | None
    fill_price: float | None
    units: float
    status: str
    error_message: str | None = None


def _retry() -> AsyncRetrying:
    return AsyncRetrying(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=8),
        retry=retry_if_exception_type((OandaRateLimitError, OandaServerError, httpx.TransportError)),
        reraise=True,
    )


def _classify(response: httpx.Response) -> None:
    if response.status_code in (401, 403):
        raise OandaAuthError(f"OANDA auth failed ({response.status_code}): {response.text[:200]}")
    if response.status_code == 429:
        raise OandaRateLimitError(f"OANDA rate limit: {response.text[:200]}")
    if 500 <= response.status_code < 600:
        raise OandaServerError(f"OANDA server error {response.status_code}: {response.text[:200]}")
    if response.status_code >= 400:
        raise OandaError(f"OANDA HTTP {response.status_code}: {response.text[:200]}")


class OandaClient:
    def __init__(self, api_key: str, account_id: str, base_url: str) -> None:
        self._api_key = api_key
        self._account_id = account_id
        self._base_url = base_url.rstrip("/")
        self._headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

    def _url(self, path: str) -> str:
        return f"{self._base_url}{path}"

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict:
        async for attempt in _retry():
            with attempt:
                async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
                    response = await client.get(self._url(path), headers=self._headers, params=params)
                _classify(response)
                return response.json()
        raise OandaError("unreachable")  # pragma: no cover - retry exhausted path

    async def get_candles(
        self,
        instrument: str,
        granularity: str,
        count: int | None = None,
        to: str | None = None,
    ) -> list[OandaCandle]:
        """Fetch candles for an instrument.

        Always sends alignmentTimezone=UTC, dailyAlignment=0, smooth=false so
        boundaries are UTC-aligned and DST-stable.
        """
        params: dict[str, Any] = {
            "granularity": granularity,
            "alignmentTimezone": "UTC",
            "dailyAlignment": 0,
            "smooth": "false",
        }
        if count is not None:
            params["count"] = count
        if to is not None:
            params["to"] = to
        data = await self._get(f"/v3/instruments/{instrument}/candles", params=params)
        return [_parse_candle(c) for c in data.get("candles", []) if not c.get("complete", True) or True]

    async def get_account(self) -> OandaAccount:
        data = await self._get(f"/v3/accounts/{self._account_id}")
        a = data.get("account", {})
        return OandaAccount(
            id=str(a.get("id", self._account_id)),
            currency=str(a.get("currency", "USD")),
            balance=float(a.get("balance", 0.0)),
            margin_used=float(a.get("marginUsed", 0.0)),
            margin_available=float(a.get("marginAvailable", 0.0)),
            unrealized_pnl=float(a.get("unrealizedPL", 0.0)),
            tradeable=bool(a.get("tradeable", False)),
        )

    async def get_positions(self) -> list[OandaPosition]:
        data = await self._get(f"/v3/accounts/{self._account_id}/positions")
        result: list[OandaPosition] = []
        for p in data.get("positions", []):
            instrument = str(p.get("instrument", ""))
            long_units = float(p.get("long", {}).get("units", 0) or 0)
            short_units = float(p.get("short", {}).get("units", 0) or 0)
            units = long_units + short_units  # OANDA returns signed short units
            if units == 0:
                continue
            avg_price = float(
                (p.get("long") or {}).get("averagePrice", 0.0) or 0.0
            ) or float((p.get("short") or {}).get("averagePrice", 0.0) or 0.0)
            unrealized = float(
                (p.get("long") or {}).get("unrealizedPL", 0.0) or 0.0
            ) + float((p.get("short") or {}).get("unrealizedPL", 0.0) or 0.0)
            result.append(
                OandaPosition(
                    instrument=instrument,
                    units=units,
                    avg_price=avg_price,
                    unrealized_pnl=unrealized,
                )
            )
        return result

    async def place_order(
        self,
        *,
        instrument: str,
        units: int,
        side: str,
        idempotency_key: str,
        stop_loss_price: float | None,
        time_in_force: str = "FOK",
    ) -> OandaOrderResult:
        """POST /v20/accounts/{id}/orders. Idempotent via clientExtensions.id.

        5xx and 429 are retried (tenacity); 4xx raises OandaOrderError immediately.
        """
        units_signed = abs(units) if side == "LONG" else -abs(units)
        order_payload: dict = {
            "type": "MARKET",
            "instrument": instrument,
            "units": str(units_signed),
            "timeInForce": time_in_force,
            "clientExtensions": {"id": idempotency_key, "tag": "MRG-ENTRY"},
        }
        if stop_loss_price is not None:
            order_payload["stopLossOnFill"] = {
                "price": str(stop_loss_price), "timeInForce": "GTC",
            }
        body = {"order": order_payload}

        async def _do() -> OandaOrderResult:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
                response = await client.post(
                    self._url(f"/accounts/{self._account_id}/orders"),
                    headers=self._headers,
                    json=body,
                )
            if (
                400 <= response.status_code < 500
                and response.status_code not in (401, 403, 429)
            ):
                raise OandaOrderError(
                    f"OANDA order rejected ({response.status_code}): {response.text[:200]}"
                )
            _classify(response)
            data = response.json()
            create_tx = data.get("orderCreateTransaction", {})
            fill_tx = data.get("orderFillTransaction")
            if fill_tx is not None:
                return OandaOrderResult(
                    order_id=str(create_tx.get("id", "")),
                    trade_id=str(fill_tx["id"]) if fill_tx.get("id") else None,
                    fill_price=float(fill_tx["price"]) if "price" in fill_tx else None,
                    units=float(fill_tx.get("units", units_signed)),
                    status="FILLED",
                )
            return OandaOrderResult(
                order_id=str(create_tx.get("id", "")),
                trade_id=None,
                fill_price=None,
                units=float(units_signed),
                status="SUBMITTED",
            )

        async for attempt in _retry():
            with attempt:
                return await _do()
        raise OandaError("unreachable")  # pragma: no cover - retry exhausted path

    async def cancel_order(self, *, order_id: str) -> OandaOrderResult:
        """PUT /v20/accounts/{id}/orders/{order_id}/cancel."""
        async def _do() -> OandaOrderResult:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
                response = await client.put(
                    self._url(f"/accounts/{self._account_id}/orders/{order_id}/cancel"),
                    headers=self._headers,
                )
            _classify(response)
            data = response.json()
            cancel_tx = data.get("orderCancelTransaction", {})
            return OandaOrderResult(
                order_id=str(cancel_tx.get("orderID", order_id)),
                trade_id=None,
                fill_price=None,
                units=0.0,
                status="CANCELLED",
            )

        async for attempt in _retry():
            with attempt:
                return await _do()
        raise OandaError("unreachable")  # pragma: no cover - retry exhausted path

    async def modify_order_stop_loss(
        self, *, order_id: str, stop_loss_price: float
    ) -> OandaOrderResult:
        """PUT /v20/accounts/{id}/orders/{order_id} with new stopLoss."""
        body = {"order": {"stopLoss": {"price": str(stop_loss_price), "timeInForce": "GTC"}}}

        async def _do() -> OandaOrderResult:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
                response = await client.put(
                    self._url(f"/accounts/{self._account_id}/orders/{order_id}"),
                    headers=self._headers,
                    json=body,
                )
            _classify(response)
            data = response.json()
            create_tx = data.get("orderCreateTransaction", {})
            return OandaOrderResult(
                order_id=str(create_tx.get("id", order_id)),
                trade_id=None,
                fill_price=None,
                units=0.0,
                status="FILLED",
            )

        async for attempt in _retry():
            with attempt:
                return await _do()
        raise OandaError("unreachable")  # pragma: no cover - retry exhausted path

    async def close_position(
        self,
        *,
        instrument: str,
        side: str,
        units: int | str = "ALL",
    ) -> OandaOrderResult:
        """PUT /v20/accounts/{id}/positions/{instrument}/close.

        Per-instrument close. units='ALL' closes the entire long (or short) side.
        """
        units_key = "longUnits" if side == "LONG" else "shortUnits"
        body: dict = {units_key: "ALL" if units == "ALL" else str(int(units))}

        async def _do() -> OandaOrderResult:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
                response = await client.put(
                    self._url(f"/accounts/{self._account_id}/positions/{instrument}/close"),
                    headers=self._headers,
                    json=body,
                )
            _classify(response)
            data = response.json()
            side_prefix = "long" if side == "LONG" else "short"
            create_tx = data.get(f"{side_prefix}OrderCreateTransaction", {})
            fill_tx = data.get(f"{side_prefix}OrderFillTransaction")
            return OandaOrderResult(
                order_id=str(create_tx.get("id", "")),
                trade_id=str(fill_tx["id"]) if fill_tx and "id" in fill_tx else None,
                fill_price=float(fill_tx["price"]) if fill_tx and "price" in fill_tx else None,
                units=float(fill_tx.get("units", units)) if fill_tx else float(units),
                status="FILLED" if fill_tx else "SUBMITTED",
            )

        async for attempt in _retry():
            with attempt:
                return await _do()
        raise OandaError("unreachable")  # pragma: no cover - retry exhausted path

    async def get_order(self, *, order_id: str) -> dict:
        """GET /v20/accounts/{id}/orders/{order_id}."""
        async def _do() -> dict:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
                response = await client.get(
                    self._url(f"/accounts/{self._account_id}/orders/{order_id}"),
                    headers=self._headers,
                )
            _classify(response)
            return response.json()

        async for attempt in _retry():
            with attempt:
                return await _do()
        raise OandaError("unreachable")  # pragma: no cover - retry exhausted path

    async def get_pending_orders(self) -> list[dict]:
        """GET /v20/accounts/{id}/pendingOrders."""
        async def _do() -> list[dict]:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
                response = await client.get(
                    self._url(f"/accounts/{self._account_id}/pendingOrders"),
                    headers=self._headers,
                )
            _classify(response)
            return response.json().get("orders", [])

        async for attempt in _retry():
            with attempt:
                return await _do()
        raise OandaError("unreachable")  # pragma: no cover - retry exhausted path

    async def get_trades_for_position(self, *, instrument: str) -> list[dict]:
        """GET /v20/accounts/{id}/trades?instrument={instrument}."""
        async def _do() -> list[dict]:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
                response = await client.get(
                    self._url(f"/accounts/{self._account_id}/trades"),
                    params={"instrument": instrument},
                    headers=self._headers,
                )
            _classify(response)
            return response.json().get("trades", [])

        async for attempt in _retry():
            with attempt:
                return await _do()
        raise OandaError("unreachable")  # pragma: no cover - retry exhausted path


def _parse_candle(c: dict) -> OandaCandle:
    mid = c.get("mid", {})
    return OandaCandle(
        timestamp=_parse_oanda_time(c["time"]),
        open=float(mid.get("o", 0.0)),
        high=float(mid.get("h", 0.0)),
        low=float(mid.get("l", 0.0)),
        close=float(mid.get("c", 0.0)),
        volume=int(c.get("volume", 0)),
    )


def _parse_oanda_time(s: str) -> datetime:
    # OANDA returns RFC3339 like "2026-08-01T20:00:00.000000000Z"
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s)
