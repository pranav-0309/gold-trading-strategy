"""Typed exceptions raised by the Telegram Bot client.

Mirrors `mrg/data/errors.py` (OANDA): callers pattern-match on the class to
decide whether to retry, alert, or escalate.
"""
from __future__ import annotations


class TelegramBotError(Exception):
    """Base class for all Telegram client errors. Carries the API's description."""

    def __init__(self, message: str, *, status_code: int | None = None, description: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.description = description


class TelegramAuthError(TelegramBotError):
    """401 / 403 — bot token is missing, invalid, or revoked. CRITICAL."""


class TelegramRateLimitError(TelegramBotError):
    """429 — too many requests. Caller should back off."""


class TelegramServerError(TelegramBotError):
    """5xx — transient. Tenacity retries with exponential backoff."""


class TelegramChatNotFoundError(TelegramBotError):
    """400 / 403 with `chat not found` or `bot was blocked` — user must re-discover."""
