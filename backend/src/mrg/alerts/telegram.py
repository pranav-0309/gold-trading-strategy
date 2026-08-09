"""Async httpx wrapper around the Telegram Bot API.

Mirrors `mrg/data/oanda_client.py` patterns: typed exceptions, tenacity retry
on transient errors (5xx / 429), no retry on 4xx.

API reference: https://core.telegram.org/bots/api
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from mrg.alerts.errors import (
    TelegramAuthError,
    TelegramBotError,
    TelegramChatNotFoundError,
    TelegramRateLimitError,
    TelegramServerError,
)


@dataclass(frozen=True)
class MessageSentResult:
    message_id: int
    chat_id: str


class TelegramBot:
    """Thin async wrapper around Telegram Bot API."""

    BASE_URL = "https://api.telegram.org"

    def __init__(self, bot_token: str) -> None:
        self.bot_token = bot_token
        self._client: httpx.AsyncClient | None = None

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.BASE_URL, timeout=10.0)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict:
        """Make an API call with tenacity retry on transient errors."""
        client = await self._ensure_client()
        url = f"/bot{self.bot_token}{path}"
        last_exc: Exception | None = None
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential(multiplier=2, min=2, max=8),
                retry=retry_if_exception_type(
                    (TelegramRateLimitError, TelegramServerError, httpx.TransportError)
                ),
                reraise=True,
            ):
                with attempt:
                    response = await client.request(method, url, **kwargs)
                    last_exc = None
                    return self._handle_response(response)
        except (TelegramRateLimitError, TelegramServerError, httpx.TransportError) as e:
            last_exc = e
        # If we get here, all retries exhausted
        assert last_exc is not None
        raise last_exc

    def _handle_response(self, response: httpx.Response) -> dict:
        """Map HTTP status + body to typed exception or parsed JSON."""
        status = response.status_code
        try:
            body = response.json()
        except Exception:
            body = {}

        if status == 401 or status == 403:
            raise TelegramAuthError(
                f"Telegram auth error {status}",
                status_code=status,
                description=body.get("description"),
            )

        if status == 429:
            raise TelegramRateLimitError(
                f"Telegram rate limit",
                status_code=status,
                description=body.get("description"),
            )

        if 500 <= status < 600:
            raise TelegramServerError(
                f"Telegram server error {status}",
                status_code=status,
                description=body.get("description"),
            )

        if status >= 400:
            desc = (body.get("description") or "").lower()
            if "chat not found" in desc or "bot was blocked" in desc:
                raise TelegramChatNotFoundError(
                    f"Chat not found",
                    status_code=status,
                    description=body.get("description"),
                )
            raise TelegramBotError(
                f"Telegram error {status}",
                status_code=status,
                description=body.get("description"),
            )

        if not body.get("ok", False):
            desc = (body.get("description") or "").lower()
            if "chat not found" in desc or "bot was blocked" in desc:
                raise TelegramChatNotFoundError(
                    f"Chat not found",
                    status_code=status,
                    description=body.get("description"),
                )
            raise TelegramBotError(
                f"Telegram API returned ok=false",
                status_code=status,
                description=body.get("description"),
            )

        return body

    async def send_message(self, *, chat_id: str, text: str) -> MessageSentResult:
        """POST /bot{token}/sendMessage. Returns MessageSentResult on success."""
        body = await self._request(
            "POST",
            "/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
        )
        result = body["result"]
        return MessageSentResult(message_id=result["message_id"], chat_id=str(result["chat"]["id"]))

    async def get_updates(
        self, *, offset: int | None = None, timeout_seconds: int = 0
    ) -> list[dict]:
        """GET /bot{token}/getUpdates. Used for chat_id discovery only.

        `timeout_seconds=0` disables long-polling (Railway doesn't support it
        well); we accept the small overhead of repeated short polls.
        """
        params: dict[str, Any] = {"timeout": timeout_seconds}
        if offset is not None:
            params["offset"] = offset
        body = await self._request("GET", "/getUpdates", params=params)
        return body.get("result", [])
