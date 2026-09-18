"""Lifecycle manager tests: reconcile + trailing/BE + time/kill closes (plan §7.2, §12).

``app/live/lifecycle.py`` driven with a scripted ``FakeBroker`` and the
in-memory trade store only. No live MT5, no network, no database, no keys.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Literal

import pytest

from app.broker.base import DealData, OrderRejected, PositionData
from app.broker.fake import FakeBroker
from app.live.lifecycle import InMemoryTradeStore, LifecycleConfig, LifecycleManager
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
) -> PositionData:
    return PositionData(
        ticket=ticket,
        symbol=GOLD,
        side=side,
        volume=1.0,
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
) -> None:
    await store.record_open(
        ticket,
        symbol=GOLD,
        direction=direction,
        lots=1.0,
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


async def test_before_flat_time_no_weekend_close() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "201")
    broker.open_positions = [_position(201)]
    manager = _manager(store, broker)

    result = await manager.run_cycle(
        prices=_prices(ENTRY + 1.0), now_ms=NOW, now_utc=_friday(21, 44)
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
