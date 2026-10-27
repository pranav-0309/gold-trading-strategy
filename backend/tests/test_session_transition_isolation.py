"""Session-transition isolation: notify tag, close-doc ``method``, cooldown guard.

Plan §9.3, lifecycle side: ST trade messages carry the strategy tag (non-ST
messages unchanged), ``notify_text`` sends its raw message, the emitted
close document carries ``method``, and a session-transition loss never arms
the core ``LossCooldown`` — via the broker-deal path and the flatten path.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx

from app.broker.base import DealData, PositionData
from app.broker.fake import FakeBroker
from app.db.client import MongoDatabase
from app.live.cooldown import LossCooldown
from app.live.lifecycle import InMemoryTradeStore, LifecycleConfig, LifecycleManager
from app.notify.telegram import TelegramNotifier, format_trade
from app.session_transition.strategy import ST_METHOD

GOLD = "XAUUSD-VIP"
ENTRY = 2650.0
NOW = 1_755_000_000_000


def _wednesday_noon() -> datetime:
    return datetime(2026, 9, 16, 12, 0, tzinfo=UTC)


def _prices(bid: float) -> dict[str, tuple[float, float]]:
    return {GOLD: (bid, bid)}


def _st_doc(method: Any) -> dict[str, Any]:
    return {
        "direction": "long",
        "symbol": GOLD,
        "lots": 0.36,
        "entry": 4136.3,
        "sl": 4142.26,
        "tp": 4124.36,
        "ticket": "838612173",
        "session": "asian",
        "method": method,
    }


def test_format_trade_st_tag_on_open_and_close_only() -> None:
    for kind in ("open", "close"):
        assert "06:30 ST" in format_trade(kind, _st_doc(ST_METHOD))
        assert "06:30 ST" not in format_trade(kind, _st_doc("detector_only"))
        assert "06:30 ST" not in format_trade(kind, _st_doc(None))


async def test_notify_text_sends_the_raw_message() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    notifier = TelegramNotifier("TOKEN", "-100123", transport=httpx.MockTransport(handler))
    notifier.notify_text("06:30 ST skip - flat-open")
    await notifier.close()

    assert len(seen) == 1
    assert seen[0]["text"] == "06:30 ST skip - flat-open"


async def test_record_close_emits_method(test_db: MongoDatabase) -> None:
    from app.live.repository import TradeLifecycleRepository

    events: list[tuple[str, dict[str, Any]]] = []

    def capture(kind: str, doc: dict[str, Any]) -> None:
        events.append((kind, dict(doc)))

    repo = TradeLifecycleRepository(test_db, notifier=capture)
    await repo.record_open(
        "999",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=ENTRY - 3.0,
        tp=2670.0,
        opened_at_ms=NOW,
        session="asian",
        method=ST_METHOD,
    )
    assert (
        await repo.record_close(
            "999",
            exit_price=2644.0,
            closed_at_ms=NOW + 1,
            pnl=-600.0,
            outcome="loss",
            close_reason="broker-close",
        )
        is True
    )

    assert [kind for kind, _ in events] == ["open", "close"]
    assert [doc.get("method") for _, doc in events] == [ST_METHOD, ST_METHOD]


def _deal(ticket: int, *, profit: float) -> DealData:
    return DealData(
        ticket=ticket + 50_000,
        position_id=ticket,
        symbol=GOLD,
        side="long",
        volume=1.0,
        price=ENTRY - 6.0,
        profit=profit,
        time_ms=NOW,
    )


def _position(ticket: int, *, profit: float) -> PositionData:
    return PositionData(
        ticket=ticket,
        symbol=GOLD,
        side="long",
        volume=1.0,
        price_open=ENTRY,
        sl=ENTRY - 3.0,
        tp=2670.0,
        time_ms=NOW - 3_600_000,
        profit=profit,
        swap=0.0,
    )


async def _seed_open(store: InMemoryTradeStore, ticket: str, *, method: str | None) -> None:
    await store.record_open(
        ticket,
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=ENTRY - 3.0,
        tp=2670.0,
        opened_at_ms=NOW - 3_600_000,
        session="asian",
        method=method,
    )


def _manager_with_cooldown(
    store: InMemoryTradeStore, broker: FakeBroker
) -> tuple[LifecycleManager, LossCooldown]:
    cooldown = LossCooldown()
    manager = LifecycleManager(
        store, broker, config=LifecycleConfig(), contract_size=100.0, cooldown=cooldown
    )
    return manager, cooldown


async def _assert_deal_cooldown(method: str | None, *, stamped: int | None) -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101", method=method)
    broker.open_positions = []
    broker.deals = [_deal(101, profit=-100.0)]
    manager, cooldown = _manager_with_cooldown(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY - 6.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.broker_closed == ("101",)
    leg = await store.get_by_ticket("101")
    assert leg is not None and leg["status"] == "closed"
    assert cooldown.last_loss_ms("long") == stamped


async def test_st_deal_loss_does_not_arm_cooldown() -> None:
    await _assert_deal_cooldown(ST_METHOD, stamped=None)


async def test_core_deal_loss_arms_cooldown() -> None:
    await _assert_deal_cooldown(None, stamped=NOW)


async def _assert_flatten_cooldown(method: str | None, *, stamped: int | None) -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "201", method=method)
    broker.open_positions = [_position(201, profit=-100.0)]
    manager, cooldown = _manager_with_cooldown(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 2.0), now_ms=NOW, now_utc=_wednesday_noon(), paused=True
    )

    assert result.kill_closed == ("201",)
    leg = await store.get_by_ticket("201")
    assert leg is not None and leg["status"] == "closed"
    assert cooldown.last_loss_ms("long") == stamped


async def test_st_flatten_loss_does_not_arm_cooldown() -> None:
    await _assert_flatten_cooldown(ST_METHOD, stamped=None)


async def test_core_flatten_loss_arms_cooldown() -> None:
    await _assert_flatten_cooldown(None, stamped=NOW)


class _CountingExitJudge:
    def __init__(self) -> None:
        self.calls = 0

    async def decide(self, state: object) -> None:
        self.calls += 1
        return None


async def test_st_leg_never_reaches_the_live_exit_judge() -> None:
    for method, expected in ((ST_METHOD, 0), (None, 1)):
        store, broker = InMemoryTradeStore(), FakeBroker()
        await _seed_open(store, "301", method=method)
        broker.open_positions = [_position(301, profit=0.0)]
        judge = _CountingExitJudge()
        manager = LifecycleManager(
            store,
            broker,
            config=LifecycleConfig(time_stop_bars=16),
            exit_judge=judge,
            exit_judge_settings_fn=lambda: SimpleNamespace(exitJudgeMode="live"),
        )

        await manager.run_cycle(prices=_prices(ENTRY + 2.0), now_ms=NOW, now_utc=_wednesday_noon())

        assert judge.calls == expected
