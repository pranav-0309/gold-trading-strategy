"""Telegram notifier: formatting, transport wiring, and failure isolation."""

from __future__ import annotations

import httpx
import pytest

from app.notify.telegram import TelegramNotifier, build_notifier, format_trade


class _Settings:
    telegram_bot_token = "TOKEN"
    telegram_chat_id = "-100123"
    telegram_timeout_s = 1.0


def test_format_open_has_levels_and_ticket() -> None:
    text = format_trade(
        "open",
        {
            "direction": "short",
            "symbol": "XAUUSD-VIP",
            "lots": 0.36,
            "entry": 4136.3,
            "sl": 4142.26,
            "tp": 4124.36,
            "ticket": "838612173",
            "session": "asian",
        },
    )
    assert "SHORT XAUUSD-VIP 0.36 lots @ 4136.30" in text
    assert "SL 4142.26" in text and "TP 4124.36" in text
    assert "838612173" in text


def test_format_close_has_pnl_and_r() -> None:
    text = format_trade(
        "close",
        {
            "outcome": "win",
            "pnl": 423.72,
            "rMultiple": 1.97,
            "direction": "short",
            "symbol": "XAUUSD-VIP",
            "entry": 4136.3,
            "exit": 4124.37,
            "closeReason": "broker-close",
            "ticket": "838612173",
        },
    )
    assert "WIN +423.72 USD (+1.97R)" in text
    assert "4136.30 -> 4124.37" in text
    assert "broker-close" in text


async def test_send_posts_chat_id_and_text() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = request.content
        return httpx.Response(200, json={"ok": True})

    notifier = TelegramNotifier("TOKEN", "-100123", transport=httpx.MockTransport(handler))
    assert await notifier.send("hello") is True
    assert str(seen["url"]).endswith("/botTOKEN/sendMessage")
    assert b"-100123" in seen["body"] and b"hello" in seen["body"]


async def test_send_swallows_http_and_transport_errors() -> None:
    def rejected(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"ok": False})

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    rejected_client = TelegramNotifier("T", "C", transport=httpx.MockTransport(rejected))
    broken_client = TelegramNotifier("T", "C", transport=httpx.MockTransport(broken))
    assert await rejected_client.send("x") is False
    assert await broken_client.send("x") is False


def test_build_notifier_requires_both_credentials() -> None:
    assert build_notifier(_Settings()) is not None

    class Missing:
        telegram_bot_token = "TOKEN"
        telegram_chat_id = None

    assert build_notifier(Missing()) is None
    assert build_notifier(object()) is None


async def test_notify_trade_never_raises_on_bad_credentials() -> None:
    notifier = TelegramNotifier("bad", "bad", timeout_s=0.01)
    notifier.notify_trade("open", {"direction": "long"})
    await notifier.close()


def test_repository_swallows_notifier_failure() -> None:
    """A raising notifier must not break the trade write path."""
    from app.live.repository import TradeLifecycleRepository

    class _Collection:
        async def insert_one(self, doc: dict[str, object]) -> object:
            class _Result:
                inserted_id = "abc"

            return _Result()

    class _Db:
        def __getitem__(self, name: str) -> _Collection:
            return _Collection()

    def boom(kind: str, doc: object) -> None:
        raise RuntimeError("telegram down")

    repo = TradeLifecycleRepository(_Db(), notifier=boom)  # type: ignore[arg-type]
    repo._emit("open", {"ticket": "1"})  # must not raise


@pytest.mark.parametrize("kind", ["open", "close"])
def test_format_trade_tolerates_missing_fields(kind: str) -> None:
    assert isinstance(format_trade(kind, {}), str)
