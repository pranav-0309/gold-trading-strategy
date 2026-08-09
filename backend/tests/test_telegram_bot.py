"""Unit tests for TelegramBot — async httpx wrapper, respx-mocked."""
from __future__ import annotations

import httpx
import pytest
import respx

from mrg.alerts.errors import (
    TelegramAuthError,
    TelegramBotError,
    TelegramChatNotFoundError,
    TelegramRateLimitError,
    TelegramServerError,
)
from mrg.alerts.telegram import TelegramBot


@pytest.fixture
def bot() -> TelegramBot:
    return TelegramBot("test_token_abc")


@respx.mock
async def test_send_message_success(bot: TelegramBot) -> None:
    respx.post("https://api.telegram.org/bottest_token_abc/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 42, "chat": {"id": 12345}}})
    )
    result = await bot.send_message(chat_id="12345", text="hello")
    assert result.message_id == 42
    assert result.chat_id == "12345"


@respx.mock
async def test_send_message_401_raises_auth_error(bot: TelegramBot) -> None:
    respx.post("https://api.telegram.org/bottest_token_abc/sendMessage").mock(
        return_value=httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
    )
    with pytest.raises(TelegramAuthError):
        await bot.send_message(chat_id="12345", text="hello")


@respx.mock
async def test_send_message_chat_not_found(bot: TelegramBot) -> None:
    respx.post("https://api.telegram.org/bottest_token_abc/sendMessage").mock(
        return_value=httpx.Response(400, json={"ok": False, "description": "chat not found"})
    )
    with pytest.raises(TelegramChatNotFoundError):
        await bot.send_message(chat_id="12345", text="hello")


@respx.mock
async def test_send_message_429_retries_then_succeeds(bot: TelegramBot) -> None:
    route = respx.post("https://api.telegram.org/bottest_token_abc/sendMessage").mock(
        side_effect=[
            httpx.Response(429, json={"ok": False, "description": "Too Many Requests"}),
            httpx.Response(200, json={"ok": True, "result": {"message_id": 7, "chat": {"id": 1}}}),
        ]
    )
    result = await bot.send_message(chat_id="1", text="hi")
    assert result.message_id == 7
    assert route.call_count == 2


@respx.mock
async def test_send_message_5xx_retries_then_raises(bot: TelegramBot) -> None:
    respx.post("https://api.telegram.org/bottest_token_abc/sendMessage").mock(
        return_value=httpx.Response(500, json={"ok": False, "description": "Internal Server Error"})
    )
    with pytest.raises(TelegramServerError):
        await bot.send_message(chat_id="1", text="x")
    # tenacity retries 3 times
    assert respx.calls.call_count == 3


@respx.mock
async def test_send_message_ok_false_raises(bot: TelegramBot) -> None:
    respx.post("https://api.telegram.org/bottest_token_abc/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": False, "description": "Bad Request: chat not found"})
    )
    with pytest.raises(TelegramChatNotFoundError):
        await bot.send_message(chat_id="1", text="x")


@respx.mock
async def test_get_updates_returns_updates(bot: TelegramBot) -> None:
    respx.get("https://api.telegram.org/bottest_token_abc/getUpdates").mock(
        return_value=httpx.Response(200, json={
            "ok": True,
            "result": [{"update_id": 100, "message": {"chat": {"id": 999}, "text": "hi"}}],
        })
    )
    updates = await bot.get_updates()
    assert len(updates) == 1
    assert updates[0]["message"]["chat"]["id"] == 999


async def test_bot_aclose(bot: TelegramBot) -> None:
    await bot._ensure_client()
    await bot.aclose()  # should not raise
