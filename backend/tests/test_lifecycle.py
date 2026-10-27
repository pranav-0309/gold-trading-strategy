"""Lifecycle manager tests: reconcile + trailing/BE + time/kill closes (plan §7.2, §12).

``app/live/lifecycle.py`` driven with a scripted ``FakeBroker`` and the
in-memory trade store only. No live MT5, no network, no database, no keys.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Literal

import pytest

from app.broker.base import Bar, DealData, MarketClosed, OrderRejected, PositionData
from app.broker.fake import FakeBroker
from app.live.lifecycle import (
    M15_MS,
    BarsReader,
    CycleResult,
    InMemoryTradeStore,
    LifecycleConfig,
    LifecycleManager,
)
from app.risk.trailing import compute_trailing_stop

GOLD = "XAUUSD-VIP"
ENTRY = 2650.0
ATR = 2.0  # SL distance default = 3.0 (1.5x); 1R = 3.0; BE buffer = 10pts*0.01 = 0.10
LONG_SL = ENTRY - 3.0
LONG_TP = 2670.0
SHORT_SL = ENTRY + 3.0
SHORT_TP = 2630.0
NOW = 1_755_000_000_000

ACTORS = ("loop", "broker", "operator", "weekend", "kill-switch")


def _wednesday_noon() -> datetime:
    return datetime(2026, 9, 16, 12, 0, tzinfo=UTC)


def _friday(hh: int, mm: int) -> datetime:
    return datetime(2026, 9, 18, hh, mm, tzinfo=UTC)


def _position(
    ticket: int,
    *,
    side: Literal["long", "short"] = "long",
    price_open: float = ENTRY,
    sl: float = LONG_SL,
    tp: float = LONG_TP,
    profit: float = 0.0,
    swap: float = 0.0,
    volume: float = 1.0,
) -> PositionData:
    return PositionData(
        ticket=ticket,
        symbol=GOLD,
        side=side,
        volume=volume,
        price_open=price_open,
        sl=sl,
        tp=tp,
        time_ms=NOW - 3_600_000,
        profit=profit,
        swap=swap,
    )


def _deal(ticket: int, *, price: float, profit: float, time_ms: int = NOW) -> DealData:
    return DealData(
        ticket=ticket + 50_000,
        position_id=ticket,
        symbol=GOLD,
        side="long",
        volume=1.0,
        price=price,
        profit=profit,
        time_ms=time_ms,
    )


async def _seed_open(
    store: InMemoryTradeStore,
    ticket: str,
    *,
    direction: Literal["long", "short"] = "long",
    entry: float = ENTRY,
    sl: float = LONG_SL,
    tp: float = LONG_TP,
    lots: float = 1.0,
) -> None:
    await store.record_open(
        ticket,
        symbol=GOLD,
        direction=direction,
        lots=lots,
        entry=entry,
        sl=sl,
        tp=tp,
        opened_at_ms=NOW - 3_600_000,
        session="london",
        setup_id="setup-1",
        agent_run_id="run-1",
        risk_inputs={"entryAtr": ATR},
        reason="test-open",
    )


def _prices(bid: float, ask: float | None = None) -> dict[str, tuple[float, float]]:
    return {GOLD: (bid, bid if ask is None else ask)}


def _manager(
    store: InMemoryTradeStore, broker: FakeBroker, **overrides: object
) -> LifecycleManager:
    config = LifecycleConfig(**overrides)  # type: ignore[arg-type]
    return LifecycleManager(store, broker, config=config)


class RecordingOutcomeLog:
    """DecisionLog double: records outcome links."""

    def __init__(self) -> None:
        self.links: list[tuple[str, dict[str, object]]] = []

    async def link_outcome(self, setup_id: str, **kwargs: object) -> None:
        self.links.append((setup_id, kwargs))


class CountingCloseBroker(FakeBroker):
    """FakeBroker that counts close attempts (including failed ones)."""

    def __init__(self) -> None:
        super().__init__()
        self.close_calls = 0

    async def close_position(self, ticket: int) -> bool:
        self.close_calls += 1
        return await super().close_position(ticket)


GOLD_CONTRACT_SIZE = 100.0


def _bars(*, high: float, low: float, from_ms: int, to_ms: int) -> list[Bar]:
    """Two M15 bars spanning the window, all with the same extreme."""
    return [
        Bar(time=from_ms // 1000, open=ENTRY, high=high, low=low, close=ENTRY, volume=1),
        Bar(time=to_ms // 1000, open=ENTRY, high=high, low=low, close=ENTRY, volume=1),
    ]


def _m15_bar(time_ms: int, *, high: float, low: float) -> Bar:
    return Bar(time=time_ms // 1000, open=ENTRY, high=high, low=low, close=ENTRY, volume=1)


def _manager_with_bars(
    store: InMemoryTradeStore,
    broker: FakeBroker,
    bars_fn: BarsReader,
    **overrides: object,
) -> LifecycleManager:
    config = LifecycleConfig(**overrides)  # type: ignore[arg-type]
    return LifecycleManager(
        store, broker, config=config, bars_fn=bars_fn, contract_size=GOLD_CONTRACT_SIZE
    )


# ---------------------------------------------------------------------------
# happy path: open → BE → trail → broker close
# ---------------------------------------------------------------------------


async def test_hold_below_1r_issues_no_modify() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = [_position(101)]
    manager = _manager(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 2.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.modified == ()
    assert result.held == ("101",)
    assert broker.modifies == []
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert [event["kind"] for event in leg["lifecycle"]] == ["open"]


async def test_open_to_be_to_trail_happy_path() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = [_position(101)]
    manager = _manager(store, broker)

    cycle1 = await manager.run_cycle(
        prices=_prices(ENTRY + 2.0), now_ms=NOW, now_utc=_wednesday_noon()
    )
    assert cycle1.held == ("101",)

    cycle2 = await manager.run_cycle(
        prices=_prices(ENTRY + 3.0), now_ms=NOW + 5_000, now_utc=_wednesday_noon()
    )
    assert cycle2.modified == ("101",)
    assert broker.modifies == [(101, ENTRY + 0.10, LONG_TP)]

    cycle3 = await manager.run_cycle(
        prices=_prices(ENTRY + 10.0), now_ms=NOW + 10_000, now_utc=_wednesday_noon()
    )
    assert cycle3.modified == ("101",)
    assert broker.modifies == [(101, ENTRY + 0.10, LONG_TP), (101, ENTRY + 6.0, LONG_TP)]

    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert [event["kind"] for event in leg["lifecycle"]] == ["open", "modify", "modify"]
    assert [event["actor"] for event in leg["lifecycle"]] == ["loop", "loop", "loop"]
    assert [event["reason"] for event in leg["lifecycle"]] == [
        "test-open",
        "break-even",
        "trailing",
    ]
    assert leg["sl"] == ENTRY + 6.0


async def test_calculator_output_drives_modify_one_to_one() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = [_position(101)]
    manager = _manager(store, broker)

    current = ENTRY + 8.5
    expected = compute_trailing_stop(
        entry=ENTRY,
        current=current,
        direction="long",
        entry_atr=ATR,
        excursion=current,
        current_sl=LONG_SL,
    )
    assert expected is not None

    result = await manager.run_cycle(prices=_prices(current), now_ms=NOW, now_utc=_wednesday_noon())

    assert result.modified == ("101",)
    assert broker.modifies == [(101, expected, LONG_TP)]
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["lifecycle"][-1]["sl"] == expected


async def test_widening_never_applied_after_pullback() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101", sl=ENTRY + 6.0)
    broker.open_positions = [_position(101, sl=ENTRY + 6.0)]
    manager = _manager(store, broker)

    # Price pulls back: the raw BE/trail candidate sits below the tight stop.
    result = await manager.run_cycle(
        prices=_prices(ENTRY + 3.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert broker.modifies == []
    assert result.modified == ()
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["sl"] == ENTRY + 6.0
    assert [event["kind"] for event in leg["lifecycle"]] == ["open"]


async def test_short_side_be_move() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "102", direction="short", sl=SHORT_SL, tp=SHORT_TP)
    broker.open_positions = [_position(102, side="short", sl=SHORT_SL, tp=SHORT_TP)]
    manager = _manager(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY - 2.0, ENTRY - 3.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.modified == ("102",)
    assert broker.modifies == [(102, ENTRY - 0.10, SHORT_TP)]
    leg = await store.get_by_ticket("102")
    assert leg is not None
    assert leg["lifecycle"][-1]["reason"] == "break-even"


# ---------------------------------------------------------------------------
# reconcile: adopted externals + missing tickets
# ---------------------------------------------------------------------------


async def test_adopted_externals_flagged_and_managed(caplog: pytest.LogCaptureFixture) -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    broker.open_positions = [_position(777)]
    manager = _manager(store, broker)

    with caplog.at_level(logging.WARNING):
        result = await manager.run_cycle(
            prices=_prices(ENTRY + 1.0), now_ms=NOW, now_utc=_wednesday_noon()
        )

    assert result.adopted == ("777",)
    leg = await store.get_by_ticket("777")
    assert leg is not None
    assert leg["externallyOpened"] is True
    assert leg["lifecycle"][0]["kind"] == "adopt"
    assert leg["lifecycle"][0]["actor"] == "loop"
    assert "externally-opened" in str(leg["lifecycle"][0]["reason"])
    assert "externally-opened" in caplog.text


async def test_missing_ticket_resolved_via_deal() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = []
    broker.deals = [_deal(101, price=ENTRY + 6.0, profit=600.0)]
    manager = _manager(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 6.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.broker_closed == ("101",)
    assert result.unknown_exits == ()
    leg = await store.get_by_ticket("101")
    assert leg is not None  # never deleted, only resolved
    assert leg["status"] == "closed"
    assert leg["exit"] == ENTRY + 6.0
    assert leg["pnl"] == 600.0
    assert leg["outcome"] == "win"
    assert leg["closeReason"] == "broker-close"
    assert leg["lifecycle"][-1]["kind"] == "close"
    assert leg["lifecycle"][-1]["actor"] == "broker"
    assert await store.list_open() == []


async def test_missing_ticket_without_deal_is_unknown_exit() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = []
    broker.deals = []
    manager = _manager(store, broker)

    result = await manager.run_cycle(prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon())

    assert result.unknown_exits == ("101",)
    assert result.broker_closed == ()
    leg = await store.get_by_ticket("101")
    assert leg is not None  # loud and counted, never auto-deleted
    assert leg["status"] == "closed"
    assert leg["closeReason"] == "unknown-exit"
    assert leg["pnl"] == 0.0
    assert leg["outcome"] == "breakeven"
    assert leg["lifecycle"][-1]["actor"] == "broker"
    assert await store.list_open() == []


async def test_deals_history_failure_leaves_leg_open_for_retry() -> None:
    from app.broker.base import BrokerUnavailable

    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = []
    broker.fail_with["deals_by_time"] = BrokerUnavailable("terminal down")
    manager = _manager(store, broker)

    result = await manager.run_cycle(prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon())

    assert result.broker_closed == ()
    assert result.unknown_exits == ()
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["status"] == "open"


# ---------------------------------------------------------------------------
# weekend flatten + kill-switch flatten
# ---------------------------------------------------------------------------


async def test_weekend_flatten_closes_all() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "201")
    await _seed_open(store, "202", direction="short", sl=SHORT_SL, tp=SHORT_TP)
    broker.open_positions = [
        _position(201, profit=100.0),
        _position(202, side="short", sl=SHORT_SL, tp=SHORT_TP, profit=-50.0),
    ]
    manager = _manager(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 10.0, ENTRY + 10.0), now_ms=NOW, now_utc=_friday(21, 46)
    )

    assert set(result.weekend_closed) == {"201", "202"}
    assert result.modified == ()
    assert broker.open_positions == []
    assert set(broker.closed_tickets) == {201, 202}
    for ticket in ("201", "202"):
        leg = await store.get_by_ticket(ticket)
        assert leg is not None
        assert leg["status"] == "closed"
        assert leg["closeReason"] == "weekend-flatten"
        assert leg["lifecycle"][-1]["actor"] == "weekend"
        assert leg["lifecycle"][-1]["price"] is not None
    assert (await store.get_by_ticket("201"))["pnl"] == 100.0


async def test_weekend_flatten_links_the_decision_outcome() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "201")
    broker.open_positions = [_position(201, profit=100.0)]
    log = RecordingOutcomeLog()
    manager = LifecycleManager(
        store, broker, config=LifecycleConfig(), contract_size=100.0, decision_log=log
    )

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 2.0), now_ms=NOW, now_utc=_friday(20, 31)
    )

    assert result.weekend_closed == ("201",)
    setup_id, kwargs = log.links[0]
    assert setup_id == "setup-1"
    assert kwargs["trade_id"] == "201"
    assert kwargs["outcome"] == "win"
    assert kwargs["close_reason"] == "weekend-flatten"


async def test_weekend_flatten_stamps_a_loss() -> None:
    from app.live.cooldown import LossCooldown

    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "201")
    broker.open_positions = [_position(201, profit=-100.0)]
    cooldown = LossCooldown()
    manager = LifecycleManager(
        store, broker, config=LifecycleConfig(), contract_size=100.0, cooldown=cooldown
    )

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 2.0), now_ms=NOW, now_utc=_friday(20, 31)
    )

    assert result.weekend_closed == ("201",)
    assert cooldown.last_loss_ms("long") == NOW


async def test_before_flat_time_no_weekend_close() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "201")
    broker.open_positions = [_position(201)]
    manager = _manager(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 1.0), now_ms=NOW, now_utc=_friday(20, 29)
    )

    assert result.weekend_closed == ()
    assert result.held == ("201",)
    assert broker.open_positions != []


async def test_kill_switch_flattens_everything() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "201")
    await _seed_open(store, "202", direction="short", sl=SHORT_SL, tp=SHORT_TP)
    broker.open_positions = [
        _position(201, profit=25.0),
        _position(202, side="short", sl=SHORT_SL, tp=SHORT_TP, profit=10.0),
    ]
    manager = _manager(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 10.0, ENTRY - 10.0),
        now_ms=NOW,
        now_utc=_wednesday_noon(),
        paused=True,
    )

    assert set(result.kill_closed) == {"201", "202"}
    assert result.modified == ()
    assert result.weekend_closed == ()
    assert broker.open_positions == []
    for ticket in ("201", "202"):
        leg = await store.get_by_ticket(ticket)
        assert leg is not None
        assert leg["status"] == "closed"
        assert leg["closeReason"] == "kill-switch"
        assert leg["lifecycle"][-1]["actor"] == "kill-switch"


async def test_kill_switch_wins_over_weekend() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "201")
    broker.open_positions = [_position(201)]
    manager = _manager(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 1.0), now_ms=NOW, now_utc=_friday(21, 46), paused=True
    )

    assert result.kill_closed == ("201",)
    assert result.weekend_closed == ()


# ---------------------------------------------------------------------------
# modify failure + lifecycle metadata integrity
# ---------------------------------------------------------------------------


async def test_modify_rejection_appends_note_and_stays_managed() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = [_position(101)]
    broker.fail_with["modify_position"] = OrderRejected(10016, "invalid stops")
    manager = _manager(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 3.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.modify_failures == ("101",)
    assert result.modified == ()
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["status"] == "open"
    assert leg["lifecycle"][-1]["kind"] == "note"
    assert leg["lifecycle"][-1]["actor"] == "loop"


async def test_every_transition_carries_timestamp_actor_price_reason() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = [_position(101, profit=120.0)]
    manager = _manager(store, broker)

    await manager.run_cycle(prices=_prices(ENTRY + 3.0), now_ms=NOW, now_utc=_wednesday_noon())
    await manager.run_cycle(
        prices=_prices(ENTRY + 10.0), now_ms=NOW + 5_000, now_utc=_wednesday_noon()
    )
    broker.open_positions = []
    broker.deals = [_deal(101, price=ENTRY + 10.0, profit=1000.0, time_ms=NOW + 8_000)]
    await manager.run_cycle(
        prices=_prices(ENTRY + 10.0), now_ms=NOW + 10_000, now_utc=_wednesday_noon()
    )

    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert [event["kind"] for event in leg["lifecycle"]] == ["open", "modify", "modify", "close"]
    for event in leg["lifecycle"]:
        assert isinstance(event["timestamp"], int)
        assert event["actor"] in ACTORS
        assert event["price"] is not None
        assert event["reason"] is not None


async def test_trailing_disabled_holds_everything() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = [_position(101)]
    manager = _manager(store, broker, trailing_enabled=False)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 10.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.held == ("101",)
    assert broker.modifies == []


# ---------------------------------------------------------------------------
# excursion persistence (§2.8) + P&L semantics (§2.9) + reconcile notes (§6.8)
# ---------------------------------------------------------------------------


async def test_excursion_survives_manager_restart() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = [_position(101)]
    manager = _manager(store, broker)

    await manager.run_cycle(
        prices=_prices(ENTRY + 10.0), now_ms=NOW, now_utc=_wednesday_noon()
    )
    assert manager.excursion_for("101") == ENTRY + 10.0
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["excursion"] == ENTRY + 10.0

    # Simulate a restart: a fresh manager reseeds from the stored mark
    # instead of falling back to the entry price.
    restarted = _manager(store, broker)
    assert restarted.excursion_for("101") is None
    await restarted.run_cycle(
        prices=_prices(ENTRY + 5.0), now_ms=NOW + 5_000, now_utc=_wednesday_noon()
    )
    assert restarted.excursion_for("101") == ENTRY + 10.0
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["excursion"] == ENTRY + 10.0


async def test_memory_store_round_trips_excursion() -> None:
    store = InMemoryTradeStore()
    await store.record_open(
        "101",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=LONG_SL,
        tp=LONG_TP,
        opened_at_ms=NOW - 3_600_000,
        session="london",
        excursion=ENTRY + 4.0,
    )
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["excursion"] == ENTRY + 4.0

    assert (
        await store.record_modify(
            "101", sl=LONG_SL, tp=LONG_TP, timestamp_ms=NOW, excursion=ENTRY + 6.0
        )
        is True
    )
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["excursion"] == ENTRY + 6.0

    assert await store.save_excursion("101", ENTRY + 7.0) is True
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["excursion"] == ENTRY + 7.0
    assert [event["kind"] for event in leg["lifecycle"]] == ["open", "modify"]

    assert await store.save_excursion("no-such-ticket", 1.0) is False


async def test_close_links_the_decision_outcome() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = []
    broker.deals = [_deal(101, price=ENTRY + 6.0, profit=600.0)]
    log = RecordingOutcomeLog()
    manager = LifecycleManager(
        store, broker, config=LifecycleConfig(), contract_size=100.0, decision_log=log
    )

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 6.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.broker_closed == ("101",)
    setup_id, kwargs = log.links[0]
    assert setup_id == "setup-1"
    assert kwargs["trade_id"] == "101"
    assert kwargs["outcome"] == "win"
    assert kwargs["r_multiple"] == pytest.approx(2.0)
    assert kwargs["mfe"] == 0.0
    assert kwargs["mae"] == 0.0
    assert kwargs["close_reason"] == "broker-close"


async def test_losing_close_stamps_the_cooldown() -> None:
    from app.live.cooldown import LossCooldown

    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = []
    broker.deals = [_deal(101, price=ENTRY - 6.0, profit=-100.0)]
    cooldown = LossCooldown()
    manager = LifecycleManager(
        store, broker, config=LifecycleConfig(), contract_size=100.0, cooldown=cooldown
    )

    result = await manager.run_cycle(
        prices=_prices(ENTRY - 6.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.broker_closed == ("101",)
    assert cooldown.last_loss_ms("long") == NOW
    assert cooldown.blocked("long", NOW + 60_000, 20) is True
    assert cooldown.blocked("short", NOW + 60_000, 20) is False


async def test_deal_close_records_deal_profit_without_swap() -> None:
    # Pins the §2.9 semantics: DealData carries no swap field and the
    # position (the only swap source) is already gone on this path, so
    # pnl is deal.profit verbatim — no swap is invented.
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = []
    broker.deals = [_deal(101, price=ENTRY + 6.0, profit=600.0)]
    manager = _manager(store, broker)

    await manager.run_cycle(prices=_prices(ENTRY + 6.0), now_ms=NOW, now_utc=_wednesday_noon())

    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["pnl"] == 600.0
    assert leg["closeReason"] == "broker-close"


async def test_adopt_appends_reconcile_note() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    broker.open_positions = [_position(777)]
    manager = _manager(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 1.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.adopted == ("777",)
    leg = await store.get_by_ticket("777")
    assert leg is not None
    assert [event["kind"] for event in leg["lifecycle"]] == ["adopt", "reconcile"]
    assert leg["lifecycle"][-1]["actor"] == "loop"
    assert leg["excursion"] == ENTRY + 1.0


async def test_unknown_exit_appends_reconcile_note() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = []
    broker.deals = []
    manager = _manager(store, broker)

    result = await manager.run_cycle(prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon())

    assert result.unknown_exits == ("101",)
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert [event["kind"] for event in leg["lifecycle"]] == ["open", "reconcile", "close"]
    assert leg["lifecycle"][-1]["kind"] == "close"


# ---------------------------------------------------------------------------
# P0-2 — adopt session/openedAt from the broker position
# ---------------------------------------------------------------------------


async def test_adopt_uses_position_time_and_classified_session() -> None:
    from app.risk.session import session_for_timestamp

    store, broker = InMemoryTradeStore(), FakeBroker()
    position = _position(777)
    broker.open_positions = [position]
    manager = _manager(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 1.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.adopted == ("777",)
    leg = await store.get_by_ticket("777")
    assert leg is not None
    assert leg["openedAt"] == position.time_ms
    assert leg["session"] == session_for_timestamp(position.time_ms)
    assert leg["session"] != "unknown"
    assert leg["session"] in ("asian", "london", "newyork", "rollover")


# ---------------------------------------------------------------------------
# P0-3 — live MAE/MFE + rMultiple with an M15 bar reader
# ---------------------------------------------------------------------------


async def test_deal_close_with_bars_records_mfe_mae_and_r_multiple() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = []
    broker.deals = [_deal(101, price=ENTRY + 6.0, profit=600.0)]

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return _bars(high=ENTRY + 8.0, low=ENTRY - 4.0, from_ms=from_ms, to_ms=to_ms)

    manager = _manager_with_bars(store, broker, bars_fn)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 6.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.broker_closed == ("101",)
    leg = await store.get_by_ticket("101")
    assert leg is not None
    # Long: mfe = (high - entry) * lots * contract = 8 * 1 * 100; mae = 4 * 100.
    assert leg["mfe"] == 800.0
    assert leg["mae"] == 400.0
    # risk_usd = lots * |entry - sl| * contract = 1 * 3 * 100 = 300; pnl 600.
    assert leg["rMultiple"] == 2.0


async def test_one_bar_trade_restores_the_entry_bar_excursions() -> None:
    """Regression: a trade inside one M15 bar used to read zero bars."""
    store, broker = InMemoryTradeStore(), FakeBroker()
    entry_ms = NOW + 2_000  # two seconds into the NOW bar
    exit_ms = NOW + 60_000  # still inside that same bar
    await store.record_open(
        "301",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=LONG_SL,
        tp=LONG_TP,
        opened_at_ms=entry_ms,
        session="london",
    )
    broker.open_positions = []
    broker.deals = [_deal(301, price=ENTRY + 6.0, profit=600.0, time_ms=exit_ms)]

    series = [
        _m15_bar(NOW - M15_MS, high=ENTRY + 50.0, low=ENTRY - 50.0),
        _m15_bar(NOW, high=ENTRY + 5.0, low=ENTRY - 2.0),
        _m15_bar(NOW + M15_MS, high=ENTRY + 99.0, low=ENTRY - 99.0),
    ]

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        start, end = from_ms // 1000, to_ms // 1000
        return [bar for bar in series if start <= bar.time <= end]

    manager = _manager_with_bars(store, broker, bars_fn)

    await manager.run_cycle(prices=_prices(ENTRY + 6.0), now_ms=exit_ms, now_utc=_wednesday_noon())

    leg = await store.get_by_ticket("301")
    assert leg is not None
    # Only the NOW bar overlaps [entry, exit]: mfe = 5 * 100, mae = 2 * 100.
    assert leg["mfe"] == 500.0
    assert leg["mae"] == 200.0


async def test_multi_bar_trade_excludes_bars_starting_after_exit() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    entry_ms = NOW + 2_000
    exit_ms = NOW + M15_MS + 60_000  # one minute into the second bar
    await store.record_open(
        "302",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=LONG_SL,
        tp=LONG_TP,
        opened_at_ms=entry_ms,
        session="london",
    )
    broker.open_positions = []
    broker.deals = [_deal(302, price=ENTRY + 6.0, profit=600.0, time_ms=exit_ms)]

    series = [
        _m15_bar(NOW, high=ENTRY + 5.0, low=ENTRY - 2.0),
        _m15_bar(NOW + M15_MS, high=ENTRY + 9.0, low=ENTRY - 6.0),
        _m15_bar(NOW + 2 * M15_MS, high=ENTRY + 99.0, low=ENTRY - 99.0),
    ]

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return list(series)

    manager = _manager_with_bars(store, broker, bars_fn)

    await manager.run_cycle(prices=_prices(ENTRY + 6.0), now_ms=exit_ms, now_utc=_wednesday_noon())

    leg = await store.get_by_ticket("302")
    assert leg is not None
    # Two overlapping bars only: mfe = 9 * 100, mae = 6 * 100 (the bar at
    # NOW + 2 * M15 opens after the exit and must not count).
    assert leg["mfe"] == 900.0
    assert leg["mae"] == 600.0


async def test_excursion_excludes_the_bar_starting_on_the_exit_boundary() -> None:
    """An exit exactly on an M15 boundary must not pull in the next bar."""
    store, broker = InMemoryTradeStore(), FakeBroker()
    entry_ms = NOW + 2_000
    exit_ms = NOW + M15_MS  # exactly the second bar's open
    await store.record_open(
        "303",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=LONG_SL,
        tp=LONG_TP,
        opened_at_ms=entry_ms,
        session="london",
    )
    broker.open_positions = []
    broker.deals = [_deal(303, price=ENTRY + 6.0, profit=600.0, time_ms=exit_ms)]

    series = [
        _m15_bar(NOW, high=ENTRY + 5.0, low=ENTRY - 2.0),
        _m15_bar(NOW + M15_MS, high=ENTRY + 9.0, low=ENTRY - 6.0),
        _m15_bar(NOW + 2 * M15_MS, high=ENTRY + 99.0, low=ENTRY - 99.0),
    ]

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return list(series)

    manager = _manager_with_bars(store, broker, bars_fn)

    await manager.run_cycle(prices=_prices(ENTRY + 6.0), now_ms=exit_ms, now_utc=_wednesday_noon())

    leg = await store.get_by_ticket("303")
    assert leg is not None
    # The bar opening at the exit boundary is not part of the trade.
    assert leg["mfe"] == 500.0
    assert leg["mae"] == 200.0


async def test_flatten_with_bars_records_mfe_mae_and_r_multiple() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "201")
    broker.open_positions = [_position(201, profit=100.0)]

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return _bars(high=ENTRY + 5.0, low=ENTRY - 1.0, from_ms=from_ms, to_ms=to_ms)

    manager = _manager_with_bars(store, broker, bars_fn)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 2.0), now_ms=NOW, now_utc=_friday(21, 46)
    )

    assert result.weekend_closed == ("201",)
    leg = await store.get_by_ticket("201")
    assert leg is not None
    assert leg["mfe"] == 500.0
    assert leg["mae"] == 100.0
    # risk_usd = 1 * 3 * 100 = 300; pnl 100 → 1/3.
    assert leg["rMultiple"] == pytest.approx(1.0 / 3.0)


async def test_short_close_with_bars_mirrors_excursions() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "102", direction="short", sl=SHORT_SL, tp=SHORT_TP)
    broker.open_positions = []
    broker.deals = [_deal(102, price=ENTRY - 6.0, profit=600.0)]

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return _bars(high=ENTRY + 4.0, low=ENTRY - 8.0, from_ms=from_ms, to_ms=to_ms)

    manager = _manager_with_bars(store, broker, bars_fn)

    await manager.run_cycle(prices=_prices(ENTRY - 6.0), now_ms=NOW, now_utc=_wednesday_noon())

    leg = await store.get_by_ticket("102")
    assert leg is not None
    # Short: mfe = (entry - low) * 100 = 8 * 100; mae = (high - entry) * 100 = 4 * 100.
    assert leg["mfe"] == 800.0
    assert leg["mae"] == 400.0


async def test_no_bars_reader_falls_back_to_zero_excursions_but_keeps_r_multiple() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = []
    broker.deals = [_deal(101, price=ENTRY + 6.0, profit=600.0)]

    manager = LifecycleManager(store, broker, config=LifecycleConfig(), contract_size=100.0)

    await manager.run_cycle(prices=_prices(ENTRY + 6.0), now_ms=NOW, now_utc=_wednesday_noon())

    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["mfe"] == 0.0
    assert leg["mae"] == 0.0
    assert leg["rMultiple"] == 2.0


async def test_bars_reader_failure_never_raises_and_records_zero() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = []
    broker.deals = [_deal(101, price=ENTRY + 6.0, profit=600.0)]

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        raise RuntimeError("history unavailable")

    manager = _manager_with_bars(store, broker, bars_fn)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 6.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.broker_closed == ("101",)
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["mfe"] == 0.0
    assert leg["mae"] == 0.0
    assert leg["rMultiple"] == 2.0


async def test_unknown_exit_records_excursions_with_zero_r_multiple() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = []
    broker.deals = []

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return _bars(high=ENTRY + 7.0, low=ENTRY - 2.0, from_ms=from_ms, to_ms=to_ms)

    manager = _manager_with_bars(store, broker, bars_fn)

    result = await manager.run_cycle(prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon())

    assert result.unknown_exits == ("101",)
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["pnl"] == 0.0
    assert leg["rMultiple"] == 0.0
    assert leg["mfe"] == 700.0
    assert leg["mae"] == 200.0


async def test_r_multiple_uses_initial_sl_after_trailing_moves_stop() -> None:
    """Review P1: rMultiple must use the entry-time stop, not the trailed one."""
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")  # entry ENTRY, sl = LONG_SL (1R = |ENTRY-LONG_SL|)
    # Trail/BE the working stop to just above entry — the old code read this.
    moved = await store.record_modify("101", sl=ENTRY + 0.10, tp=LONG_TP, timestamp_ms=NOW - 1000)
    assert moved is True
    broker.open_positions = []
    broker.deals = [_deal(101, price=ENTRY + 6.0, profit=600.0)]

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return _bars(high=ENTRY + 6.0, low=ENTRY, from_ms=from_ms, to_ms=to_ms)

    manager = _manager_with_bars(store, broker, bars_fn)

    await manager.run_cycle(prices=_prices(ENTRY + 6.0), now_ms=NOW, now_utc=_wednesday_noon())

    leg = await store.get_by_ticket("101")
    assert leg is not None
    # risk basis frozen at open: lots 1.0 * |ENTRY - LONG_SL| * 100 = 300.
    assert leg["rMultiple"] == pytest.approx(600.0 / 300.0)
    assert leg["rMultiple"] == pytest.approx(2.0)  # not the ~600 the trailed stop implied


async def test_flatten_r_multiple_uses_initial_sl_after_trailing_moves_stop() -> None:
    """Review P1: the weekend-flatten path has the same entry-time basis."""
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "201")
    await store.record_modify("201", sl=ENTRY + 0.10, tp=LONG_TP, timestamp_ms=NOW - 1000)
    broker.open_positions = [_position(201, profit=250.0, swap=0.0)]

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return _bars(high=ENTRY + 5.0, low=ENTRY - 1.0, from_ms=from_ms, to_ms=to_ms)

    manager = _manager_with_bars(store, broker, bars_fn)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 2.0), now_ms=NOW, now_utc=_friday(21, 46)
    )

    assert result.weekend_closed == ("201",)
    leg = await store.get_by_ticket("201")
    assert leg is not None
    assert leg["rMultiple"] == pytest.approx(250.0 / 300.0)


# ---------------------------------------------------------------------------
# Roadmap 3.3 — live time stop (mirrors bt_strategy's ``bars_held`` counter)
# ---------------------------------------------------------------------------


async def test_time_stop_closes_after_n_closed_bars() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")  # opened 1h ago == 4 closed M15 bars
    broker.open_positions = [_position(101, profit=25.0)]
    manager = _manager(store, broker, time_stop_bars=4)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 1.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.time_closed == ("101",)
    assert result.held == ()
    assert broker.closed_tickets == [101]
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["status"] == "closed"
    assert leg["closeReason"] == "time-stop"
    assert leg["pnl"] == 25.0
    assert leg["lifecycle"][-1]["kind"] == "close"
    assert leg["lifecycle"][-1]["actor"] == "loop"


async def test_time_stop_holds_before_n_closed_bars() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = [_position(101)]
    manager = _manager(store, broker, time_stop_bars=5, trailing_enabled=False)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 1.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.time_closed == ()
    assert result.held == ("101",)
    assert broker.closed_tickets == []


async def test_time_stop_disabled_when_none() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = [_position(101)]
    manager = _manager(store, broker, time_stop_bars=None, trailing_enabled=False)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 1.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.time_closed == ()
    assert result.held == ("101",)


async def test_time_stop_precedes_trailing() -> None:
    """A timed-out leg is market-closed, never trailed (no modify)."""
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = [_position(101)]
    manager = _manager(store, broker, time_stop_bars=4, trailing_enabled=True)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 10.0), now_ms=NOW, now_utc=_wednesday_noon()
    )

    assert result.time_closed == ("101",)
    assert result.modified == ()
    assert broker.modifies == []


def test_lifecycle_default_weekend_time_is_pre_close() -> None:
    assert LifecycleConfig().weekend_flat_time == "20:30"


async def test_weekend_flatten_failure_notes_once_per_backoff() -> None:
    """A closed market must not append a note every 5s (the 176-note bug)."""
    store, broker = InMemoryTradeStore(), CountingCloseBroker()
    await _seed_open(store, "201")
    broker.open_positions = [_position(201)]
    broker.fail_with["close_position"] = MarketClosed("Market closed")
    manager = _manager(store, broker, flatten_retry_backoff_ms=900_000)

    await manager.run_cycle(prices=_prices(ENTRY + 1.0), now_ms=NOW, now_utc=_friday(20, 31))
    leg = await store.get_by_ticket("201")
    assert leg is not None
    notes = [event for event in leg["lifecycle"] if event["kind"] == "note"]
    assert len(notes) == 1
    assert "Market closed" in str(notes[0]["reason"])
    assert broker.close_calls == 1

    # Inside the backoff: no close attempt and no second note.
    await manager.run_cycle(
        prices=_prices(ENTRY + 1.0), now_ms=NOW + 5_000, now_utc=_friday(20, 32)
    )
    leg = await store.get_by_ticket("201")
    assert leg is not None
    assert len([event for event in leg["lifecycle"] if event["kind"] == "note"]) == 1
    assert broker.close_calls == 1
    assert broker.open_positions != []

    # Past the backoff and still failing: exactly one more attempt + note.
    await manager.run_cycle(
        prices=_prices(ENTRY + 1.0), now_ms=NOW + 900_000, now_utc=_friday(20, 46)
    )
    leg = await store.get_by_ticket("201")
    assert leg is not None
    assert len([event for event in leg["lifecycle"] if event["kind"] == "note"]) == 2
    assert broker.close_calls == 2

    # The broker opens: the close succeeds and the retry latch is cleared.
    broker.fail_with.pop("close_position", None)
    result = await manager.run_cycle(
        prices=_prices(ENTRY + 1.0), now_ms=NOW + 1_800_000, now_utc=_friday(21, 1)
    )
    assert result.weekend_closed == ("201",)
    assert broker.close_calls == 3
    assert broker.open_positions == []


async def test_kill_switch_flatten_retries_immediately_after_failure() -> None:
    """The 15-minute latch is weekend-only; kill-switch keeps 5s retries."""
    store, broker = InMemoryTradeStore(), CountingCloseBroker()
    await _seed_open(store, "201")
    broker.open_positions = [_position(201)]
    broker.fail_with["close_position"] = MarketClosed("Market closed")
    manager = _manager(store, broker, flatten_retry_backoff_ms=900_000)

    first = await manager.run_cycle(
        prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon(), paused=True
    )
    assert first.kill_closed == ()
    assert broker.close_calls == 1

    second = await manager.run_cycle(
        prices=_prices(ENTRY), now_ms=NOW + 5_000, now_utc=_wednesday_noon(), paused=True
    )
    assert second.kill_closed == ()
    assert broker.close_calls == 2  # immediate retry, not a 15-minute wait

    broker.fail_with.pop("close_position", None)
    third = await manager.run_cycle(
        prices=_prices(ENTRY), now_ms=NOW + 10_000, now_utc=_wednesday_noon(), paused=True
    )
    assert third.kill_closed == ("201",)


async def test_time_stop_boundary_is_n_closed_bars() -> None:
    """Exactly N closed M15 boundaries closes; N-1 holds (the backtest counter)."""
    store, broker = InMemoryTradeStore(), FakeBroker()
    await store.record_open(
        "101",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=LONG_SL,
        tp=LONG_TP,
        opened_at_ms=NOW - 16 * 900_000,  # 16 bars ago
        session="london",
    )
    broker.open_positions = [_position(101)]
    manager = _manager(store, broker, time_stop_bars=16, trailing_enabled=False)
    due = await manager.run_cycle(
        prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon()
    )
    assert due.time_closed == ("101",)

    store2, broker2 = InMemoryTradeStore(), FakeBroker()
    await store2.record_open(
        "201",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=LONG_SL,
        tp=LONG_TP,
        opened_at_ms=NOW - 15 * 900_000,  # 15 bars ago -> one short
        session="london",
    )
    broker2.open_positions = [_position(201)]
    manager2 = _manager(store2, broker2, time_stop_bars=16, trailing_enabled=False)
    held = await manager2.run_cycle(
        prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon()
    )
    assert held.time_closed == ()
    assert held.held == ("201",)


async def test_time_stop_counts_actual_bars_across_daily_gap() -> None:
    """A 4-bar 21:00-22:00 gap must not fire the time stop 4 bars early."""
    store, broker = InMemoryTradeStore(), FakeBroker()
    opened = NOW - 16 * M15_MS
    await store.record_open(
        "101",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=LONG_SL,
        tp=LONG_TP,
        opened_at_ms=opened,
        session="london",
    )
    broker.open_positions = [_position(101)]
    # 12 real bars, then a 4-bar daily gap, then 4 bars after the gap.
    bars = [
        Bar(
            time=(opened + index * M15_MS) // 1000,
            open=ENTRY,
            high=ENTRY + 1.0,
            low=ENTRY - 1.0,
            close=ENTRY,
            volume=1,
        )
        for index in [*range(12), *range(16, 20)]
    ]

    calls: list[tuple[int, int]] = []

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        calls.append((from_ms, to_ms))
        return bars

    manager = _manager_with_bars(
        store, broker, bars_fn, time_stop_bars=16, trailing_enabled=False
    )

    # 16 clock boundaries crossed, but only 12 actual bars: not due.
    first = await manager.run_cycle(
        prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon()
    )
    assert first.time_closed == ()
    assert first.held == ("101",)

    # Four bars later: 16 actual bars have closed, so the time stop fires.
    second = await manager.run_cycle(
        prices=_prices(ENTRY), now_ms=NOW + 4 * M15_MS, now_utc=_wednesday_noon()
    )
    assert second.time_closed == ("101",)
    # The time-stop read must use the leg's opening time and the cycle clock.
    assert calls[:2] == [(opened, NOW), (opened, NOW + 4 * M15_MS)]


async def _open_at(opened: int) -> tuple[InMemoryTradeStore, FakeBroker]:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await store.record_open(
        "101",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=LONG_SL,
        tp=LONG_TP,
        opened_at_ms=opened,
        session="london",
    )
    broker.open_positions = [_position(101)]
    return store, broker


def _flat_bars(opened: int, count: int) -> list[Bar]:
    return [
        Bar(
            time=(opened + index * M15_MS) // 1000,
            open=ENTRY,
            high=ENTRY + 1.0,
            low=ENTRY - 1.0,
            close=ENTRY,
            volume=1,
        )
        for index in range(count)
    ]


async def test_live_conditional_time_stop_extends_then_closes_at_32() -> None:
    opened = NOW - 16 * M15_MS
    store, broker = await _open_at(opened)
    bars = _flat_bars(opened, 16)

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return bars

    manager = _manager_with_bars(
        store,
        broker,
        bars_fn,
        time_stop_bars=16,
        time_stop_hold_min_r=0.5,
        time_stop_extended_bars=32,
        trailing_enabled=False,
    )

    first = await manager.run_cycle(
        prices=_prices(ENTRY + 1.8), now_ms=NOW, now_utc=_wednesday_noon()
    )
    assert first.time_closed == ()
    assert first.held == ("101",)
    leg = await store.get_by_ticket("101")
    assert leg is not None
    notes = [
        event
        for event in leg["lifecycle"]
        if event["kind"] == "note" and "time-stop extended" in str(event["reason"])
    ]
    assert len(notes) == 1

    bars.extend(_flat_bars(opened, 32)[16:])
    second = await manager.run_cycle(
        prices=_prices(ENTRY + 1.8),
        now_ms=NOW + 16 * M15_MS,
        now_utc=_wednesday_noon(),
    )
    assert second.time_closed == ("101",)


async def test_live_conditional_time_stop_closes_a_stall() -> None:
    opened = NOW - 16 * M15_MS
    store, broker = await _open_at(opened)
    bars = _flat_bars(opened, 16)

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return bars

    manager = _manager_with_bars(
        store,
        broker,
        bars_fn,
        time_stop_bars=16,
        time_stop_hold_min_r=0.5,
        time_stop_extended_bars=32,
        trailing_enabled=False,
    )

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 1.2),  # +0.4R < 0.5R
        now_ms=NOW,
        now_utc=_wednesday_noon(),
    )
    assert result.time_closed == ("101",)


async def test_live_unconditional_time_stop_off_keeps_ts16() -> None:
    opened = NOW - 16 * M15_MS
    store, broker = await _open_at(opened)
    bars = _flat_bars(opened, 16)

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return bars

    manager = _manager_with_bars(
        store,
        broker,
        bars_fn,
        time_stop_bars=16,
        trailing_enabled=False,
    )

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 1.8), now_ms=NOW, now_utc=_wednesday_noon()
    )
    assert result.time_closed == ("101",)


async def test_time_stop_actual_bars_matches_wall_clock_without_gap() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    opened = NOW - 16 * M15_MS
    await store.record_open(
        "101",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=LONG_SL,
        tp=LONG_TP,
        opened_at_ms=opened,
        session="london",
    )
    broker.open_positions = [_position(101)]
    bars = [
        Bar(
            time=(opened + index * M15_MS) // 1000,
            open=ENTRY,
            high=ENTRY + 1.0,
            low=ENTRY - 1.0,
            close=ENTRY,
            volume=1,
        )
        for index in range(16)
    ]

    calls: list[tuple[int, int]] = []

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        calls.append((from_ms, to_ms))
        return bars

    manager = _manager_with_bars(
        store, broker, bars_fn, time_stop_bars=16, trailing_enabled=False
    )
    result = await manager.run_cycle(
        prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon()
    )
    assert result.time_closed == ("101",)
    assert calls[0] == (opened, NOW)


async def test_time_stop_bar_read_failure_falls_back_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        raise RuntimeError("mongo down")

    manager = _manager_with_bars(
        store, broker, bars_fn, time_stop_bars=4, trailing_enabled=False
    )
    leg = await store.get_by_ticket("101")
    assert leg is not None
    with caplog.at_level(logging.WARNING):
        assert await manager._time_stop_due(leg, NOW) is True
        assert await manager._time_stop_due(leg, NOW) is True
    assert caplog.text.count("Time-stop bar read failed") == 1


async def test_time_stop_empty_bar_window_falls_back_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return []

    manager = _manager_with_bars(
        store, broker, bars_fn, time_stop_bars=4, trailing_enabled=False
    )
    leg = await store.get_by_ticket("101")
    assert leg is not None
    with caplog.at_level(logging.WARNING):
        assert await manager._time_stop_due(leg, NOW) is True
        assert await manager._time_stop_due(leg, NOW) is True
    assert caplog.text.count("Time-stop bar window empty") == 1


# ---------------------------------------------------------------------------
# Exit judge: a model-free loss-floor close is not Jev's call
# ---------------------------------------------------------------------------


class _NoneJudge:
    """ExitJudge double: gateway down, so every call returns no decision."""

    def __init__(self) -> None:
        self.calls = 0

    async def decide(self, state: object) -> None:
        self.calls += 1
        return None


async def _open_judge_position(store: InMemoryTradeStore, broker: FakeBroker) -> None:
    """Two closed M15 bars at NOW: inside the judge window, before the base stop."""
    await store.record_open(
        "101",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=LONG_SL,
        tp=LONG_TP,
        opened_at_ms=NOW - 2 * M15_MS,
        session="london",
        setup_id="setup-1",
    )
    broker.open_positions = [_position(101)]


def _judge_manager(
    store: InMemoryTradeStore, broker: FakeBroker, judge: _NoneJudge, *, mode: str
) -> LifecycleManager:
    return LifecycleManager(
        store,
        broker,
        config=LifecycleConfig(trailing_enabled=False, time_stop_bars=16),
        exit_judge=judge,
        exit_judge_settings_fn=lambda: SimpleNamespace(exitJudgeMode=mode),
    )


async def test_live_judge_none_below_loss_floor_closes_as_loss_floor() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _open_judge_position(store, broker)
    judge = _NoneJudge()
    manager = _judge_manager(store, broker, judge, mode="live")

    result = await manager.run_cycle(
        prices=_prices(ENTRY - 1.8),  # -0.6R, under the -0.5R floor
        now_ms=NOW,
        now_utc=_wednesday_noon(),
    )

    assert judge.calls == 1
    assert result.time_closed == ("101",)
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["closeReason"] == "loss-floor"


async def test_shadow_judge_none_below_loss_floor_does_not_close() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _open_judge_position(store, broker)
    judge = _NoneJudge()
    manager = _judge_manager(store, broker, judge, mode="shadow")

    result = await manager.run_cycle(
        prices=_prices(ENTRY - 1.8),
        now_ms=NOW,
        now_utc=_wednesday_noon(),
    )

    assert judge.calls == 1
    assert result.time_closed == ()
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["status"] == "open"


# ---------------------------------------------------------------------------
# manual partial close: a shrinking broker volume shrinks the leg's lots
# ---------------------------------------------------------------------------


class RecordingPartialCloseStore(InMemoryTradeStore):
    """In-memory store that records manual partial-close writes."""

    def __init__(self) -> None:
        super().__init__()
        self.partial_closes: list[tuple[str, float, str]] = []

    async def record_partial_close(
        self, ticket: str, *, lots: float, timestamp_ms: int, reason: str
    ) -> bool:
        self.partial_closes.append((ticket, lots, reason))
        return await super().record_partial_close(
            ticket, lots=lots, timestamp_ms=timestamp_ms, reason=reason
        )


class FailingPartialCloseStore(InMemoryTradeStore):
    """In-memory store whose volume write fails, like an unreachable Mongo."""

    async def record_partial_close(
        self, ticket: str, *, lots: float, timestamp_ms: int, reason: str
    ) -> bool:
        raise RuntimeError("db down")


class StalePartialCloseStore(InMemoryTradeStore):
    """In-memory store whose partial-close write matches no open leg."""

    async def record_partial_close(
        self, ticket: str, *, lots: float, timestamp_ms: int, reason: str
    ) -> bool:
        return False


async def test_partial_close_records_remainder_and_the_close_path_sees_it() -> None:
    store, broker = RecordingPartialCloseStore(), FakeBroker()
    await _seed_open(store, "101", lots=0.10)
    broker.open_positions = [_position(101, volume=0.05, profit=30.0)]
    manager = LifecycleManager(store, broker, config=LifecycleConfig(), contract_size=100.0)

    result = await manager.run_cycle(
        prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon(), paused=True
    )

    assert len(store.partial_closes) == 1
    ticket, lots, reason = store.partial_closes[0]
    assert (ticket, lots) == ("101", 0.05)
    assert "partial-close" in reason
    # Reconcile runs before the flatten, so the close path sees the remainder.
    assert result.partial_closed == ("101",)
    assert result.kill_closed == ("101",)
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["lots"] == 0.05
    assert leg["status"] == "closed"
    # 30 / (0.05 * 3.0 * 100) = 2R from the remainder, not 1R from the old 0.10.
    assert leg["rMultiple"] == pytest.approx(2.0)


async def test_partial_close_with_no_matching_open_leg_keeps_leg_lots(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store, broker = StalePartialCloseStore(), FakeBroker()
    await _seed_open(store, "101", lots=0.10)
    broker.open_positions = [_position(101, volume=0.05)]
    manager = _manager(store, broker, trailing_enabled=False)

    with caplog.at_level(logging.WARNING, logger="app.live.lifecycle"):
        result = await manager.run_cycle(
            prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon()
        )

    assert result.held == ("101",)
    assert result.partial_closed == ()
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["lots"] == 0.10
    assert [event["kind"] for event in leg["lifecycle"]] == ["open"]
    assert "Partial-close reconcile found no open leg" in caplog.text


async def test_non_finite_broker_volume_records_no_partial_close() -> None:
    store, broker = RecordingPartialCloseStore(), FakeBroker()
    await _seed_open(store, "101", lots=0.10)
    broker.open_positions = [_position(101, volume=float("nan"))]
    manager = _manager(store, broker, trailing_enabled=False)

    result = await manager.run_cycle(prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon())

    assert store.partial_closes == []
    assert result.held == ("101",)
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["lots"] == 0.10


async def test_equal_broker_volume_records_no_partial_close() -> None:
    store, broker = RecordingPartialCloseStore(), FakeBroker()
    await _seed_open(store, "101", lots=0.10)
    broker.open_positions = [_position(101, volume=0.10)]
    manager = _manager(store, broker, trailing_enabled=False)

    result = await manager.run_cycle(prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon())

    assert store.partial_closes == []
    assert result.held == ("101",)
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert [event["kind"] for event in leg["lifecycle"]] == ["open"]


async def test_growing_broker_volume_records_no_partial_close() -> None:
    store, broker = RecordingPartialCloseStore(), FakeBroker()
    await _seed_open(store, "101", lots=0.10)
    broker.open_positions = [_position(101, volume=0.20)]
    manager = _manager(store, broker, trailing_enabled=False)

    await manager.run_cycle(prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon())

    assert store.partial_closes == []
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert [event["kind"] for event in leg["lifecycle"]] == ["open"]


async def test_partial_close_is_recorded_once_across_cycles() -> None:
    store, broker = RecordingPartialCloseStore(), FakeBroker()
    await _seed_open(store, "101", lots=0.10)
    broker.open_positions = [_position(101, volume=0.05)]
    manager = _manager(store, broker, trailing_enabled=False)

    for _ in range(2):
        await manager.run_cycle(prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon())

    assert len(store.partial_closes) == 1
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["lots"] == 0.05
    assert [event["kind"] for event in leg["lifecycle"]] == ["open", "note"]


async def test_partial_close_store_failure_does_not_abort_the_cycle() -> None:
    store, broker = FailingPartialCloseStore(), FakeBroker()
    await _seed_open(store, "101", lots=0.10)
    broker.open_positions = [_position(101, volume=0.05)]
    manager = _manager(store, broker, trailing_enabled=False)

    result = await manager.run_cycle(prices=_prices(ENTRY), now_ms=NOW, now_utc=_wednesday_noon())

    assert isinstance(result, CycleResult)
    assert result.held == ("101",)
    assert broker.closed_tickets == []
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["lots"] == 0.10
