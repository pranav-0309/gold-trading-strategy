"""Operator notifications over Telegram (open/close only, best effort).

Never raises into the trading loop: a failed send is logged and dropped.
The send is scheduled as a task so a slow Telegram API cannot stall the 5 s
scheduler cycle.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

import httpx

from app.logging_setup import log_extra

logger = logging.getLogger(__name__)

API_URL = "https://api.telegram.org/bot{token}/sendMessage"


def format_trade(kind: str, doc: Mapping[str, Any]) -> str:
    """Render one trade event as a short plain-text message."""
    tag = "  ·  06:30 ST" if doc.get("method") == "session_transition" else ""
    if kind == "open":
        return (
            f"{doc.get('direction', '?').upper()} {doc.get('symbol', '?')} "
            f"{doc.get('lots', 0)} lots @ {doc.get('entry', 0):.2f}\n"
            f"SL {doc.get('sl', 0):.2f}  TP {doc.get('tp', 0):.2f}\n"
            f"ticket {doc.get('ticket', '?')}  {doc.get('session', '?')}{tag}"
        )
    pnl = float(doc.get("pnl") or 0.0)
    r = float(doc.get("rMultiple") or 0.0)
    return (
        f"{doc.get('outcome', '?').upper()} {pnl:+.2f} USD ({r:+.2f}R)\n"
        f"{str(doc.get('direction', '?')).upper()} {doc.get('symbol') or ''} "
        f"{doc.get('entry', 0) or 0:.2f} -> {doc.get('exit', 0) or 0:.2f}\n"
        f"{doc.get('closeReason', '?')}  ticket {doc.get('ticket', '?')}{tag}"
    )


class TelegramNotifier:
    """Minimal bot-API client; disabled when token or chat id is missing."""

    def __init__(
        self,
        token: str,
        chat_id: str,
        *,
        timeout_s: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._token = token
        self._chat_id = chat_id
        self._timeout = timeout_s
        self._transport = transport
        self._tasks: set[asyncio.Task[bool]] = set()

    async def send(self, text: str) -> bool:
        """POST one message; return True on HTTP 200. Never raises."""
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(
                    API_URL.format(token=self._token),
                    json={
                        "chat_id": self._chat_id,
                        "text": text,
                        "disable_web_page_preview": True,
                    },
                )
        except Exception:
            logger.warning("Telegram send failed", extra=log_extra(error="transport"))
            return False
        if response.status_code != 200:
            logger.warning(
                "Telegram rejected message",
                extra=log_extra(status=response.status_code),
            )
            return False
        return True

    def notify_trade(self, kind: str, doc: Mapping[str, Any]) -> None:
        """Fire-and-forget one trade event. Safe to call when disabled."""
        task = asyncio.create_task(self.send(format_trade(kind, doc)))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def notify_text(self, text: str) -> None:
        """Fire-and-forget a raw message (skip notices, system notes)."""
        task = asyncio.create_task(self.send(text))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self) -> None:
        """Await in-flight sends (shutdown only)."""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)


def build_notifier(settings: Any) -> TelegramNotifier | None:
    """Build the notifier when both credentials are configured."""
    token = getattr(settings, "telegram_bot_token", None)
    chat_id = getattr(settings, "telegram_chat_id", None)
    if not token or not chat_id:
        logger.info("Telegram notifications disabled: no bot token / chat id")
        return None
    return TelegramNotifier(
        str(token),
        str(chat_id),
        timeout_s=float(getattr(settings, "telegram_timeout_s", 5.0)),
    )
