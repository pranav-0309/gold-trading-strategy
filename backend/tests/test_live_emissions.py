"""Live emission tests: contract-shaped WS events over the existing broadcaster.

Phase 5 plan §10 (build-order step 10): ``agent_event`` per pipeline stage,
``position_update`` on every lifecycle transition, ``account_snapshot`` on every
equity fold throttled at the WS fan-out (not the engine). All tests drive the
:class:`~app.services.broadcaster.Broadcaster` directly — no WS client needed —
with a scripted ``FakeBroker`` and in-memory stores only. No live MT5, no
network, no database, no keys.

The slow-client bounded-drop guarantee (bounded queue, drop-for-full, publisher
never blocked) is asserted explicitly: emissions go through
``Broadcaster.publish`` only, so a full queue increments the drop counter
instead of raising or blocking.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Literal

from app.broker.base import Bar, PositionData
from app.broker.fake import FakeBroker, make_spec
from app.broker.symbols import SymbolMap, SymbolRegistry
from app.live.equity import EquityEngine, ManagedPosition
from app.live.events import (
    build_account_snapshot_envelope,
    build_agent_event_envelopes,
    emit_position_update,
)
from app.live.lifecycle import InMemoryTradeStore, LifecycleManager
from app.live.orders import OrderOutcome, OrderProposal
from app.live.scheduler import InMemoryLoopMarker, LiveScheduler, SchedulerConfig
from app.services.broadcaster import Broadcaster, StreamEventEnvelope
from app.strategy.detector import DetectorResult, Setup
from app.strategy.params import StrategyParams

GOLD = "XAUUSD-VIP"
ENTRY = 2650.0
NOW = datetime(2026, 9, 16, 12, 0, tzinfo=UTC)  # Wednesday noon UTC: session open
NOW_MS = 1_755_000_000_000
_M15_STEP = 900


def _bar(time: int, *, close: float = ENTRY) -> Bar:
    return Bar(
        time=time,
        open=close - 1.0,
        high=close + 1.0,
        low=close - 2.0,
        close=close,
        volume=10,
    )


def _series(start: int, step: int, count: int) -> list[Bar]:
    return [_bar(start + index * step, close=ENTRY + index) for index in range(count)]


def _seed_rates(broker: FakeBroker) -> None:
    t0 = 1_700_000_000
    broker.rates["M5"] = _series(t0, 300, 3)
    broker.rates["M15"] = _series(t0, _M15_STEP, 3)
    broker.rates["H1"] = _series(t0, 3600, 3)
    broker.rates["H4"] = _series(t0, 14400, 3)


def _setup_result() -> DetectorResult:
    return DetectorResult(
        bias="long",
        setup=Setup(
            direction="long",
            bias="long",
            trigger_price=ENTRY,
            atr_at_trigger=2.0,
            reasons=("setup-ok",),
            touched_level=ENTRY,
        ),
        reasons=("setup-ok",),
        atr=2.0,
    )


def _step(agent: str, index: int) -> SimpleNamespace:
    return SimpleNamespace(
        agent=agent,
        input_hash=f"hash-{index}",
        output={"rationale": f"{agent} says go ({index})"},
        model=f"model-{index}",
        prompt_version="v1",
        latency_ms=100.0 * (index + 1),
        prompt_tokens=10,
        completion_tokens=20,
        cost_usd=0.01,
        error_code=None,
        timestamp_ms=NOW_MS + index,
    )


@dataclass(frozen=True, slots=True)
class StubSummary:
    """Minimal pipeline-result stub carrying a per-stage transcript."""

    run_id: str = "run-1"
    outcome: Literal["trade", "pass", "veto"] = "pass"
    reason: str | None = None
    proposal: Mapping[str, Any] | None = None
    steps: tuple[Any, ...] = ()
    triggered_at_ms: int = NOW_MS


class PipelineBusyError(Exception):
    def __init__(self, setup_id: str) -> None:
        super().__init__(f"pipeline busy: skipping setup {setup_id}")
        self.setup_id = setup_id


class StubLifecycle:
    async def run_cycle(
        self,
        *,
        prices: Mapping[str, tuple[float, float]],
        now_ms: int,
        now_utc: datetime,
        paused: bool = False,
    ) -> Any:
        from app.live.lifecycle import CycleResult

        return CycleResult()


def _drain(broadcaster: Broadcaster, sub: Any) -> list[StreamEventEnvelope]:
    events: list[StreamEventEnvelope] = []
    while True:
        event = sub.get_nowait()
        if event is None:
            return events
        events.append(event)


# ---------------------------------------------------------------------------
# agent_event per pipeline stage (scheduler hook)
# ---------------------------------------------------------------------------


async def test_agent_event_per_stage_contract_shape() -> None:
    broadcaster = Broadcaster()
    sub = broadcaster.subscribe()
    broker = FakeBroker()
    _seed_rates(broker)
    steps = tuple(
        _step(agent, index) for index, agent in enumerate(("technical", "forecast", "macro"))
    )
    summary = StubSummary(outcome="pass", reason="why-pass", steps=steps)

    def _detect(
        h4: Sequence[Bar],
        h1: Sequence[Bar],
        m15: Sequence[Bar],
        params: StrategyParams,
        *,
        m15_forming: bool = False,
    ) -> DetectorResult:
        assert m15_forming is False
        return _setup_result()

    async def _pipeline(*args: Any, **kwargs: Any) -> StubSummary:
        return summary

    async def _trade(proposal: OrderProposal, price: float) -> OrderOutcome:
        raise AssertionError("pass outcome must not reach the trade path")

    async def _no_sleep(_: float) -> None:
        return None

    scheduler = LiveScheduler(
        broker=broker,
        marker=InMemoryLoopMarker(),
        lifecycle=StubLifecycle(),  # type: ignore[arg-type]
        run_pipeline=_pipeline,  # type: ignore[arg-type]
        trade_fn=_trade,
        config=SchedulerConfig(stagger_s=0),
        detector=_detect,
        paused_fn=lambda: False,
        now_fn=lambda: NOW,
        calendar_fn=lambda: (),
        gate_probe_fn=lambda: (False, None),
        tick_fn=lambda: (ENTRY, ENTRY),
        sleep=_no_sleep,
        broadcaster=broadcaster,
    )
    await scheduler.run_cycle()

    agent_events = [event for event in _drain(broadcaster, sub) if event.type == "agent_event"]
    assert len(agent_events) == 3  # one per pipeline stage

    for index, envelope in enumerate(agent_events):
        run = envelope.payload["run"]
        assert run["id"] == "run-1"
        assert run["triggeredAt"] == NOW_MS
        assert run["setup"]["description"] == "live-m15-close"
        assert run["setup"]["timeframe"] == "M15"
        assert run["setup"]["bias"] in ("bullish", "bearish", "neutral")
        assert run["outcome"] == "pass"
        assert len(run["steps"]) == index + 1  # incremental replay per stage
        for step in run["steps"]:
            assert set(step) == {"agent", "model", "latencyMs", "output", "timestamp"}
            assert isinstance(step["agent"], str)
            assert isinstance(step["output"], str)
    assert [step["agent"] for step in agent_events[-1].payload["run"]["steps"]] == [
        "technical",
        "forecast",
        "macro",
    ]


async def test_agent_event_without_steps_still_emits_one() -> None:
    envelopes = build_agent_event_envelopes(
        run_id="run-9",
        triggered_at_ms=NOW_MS,
        setup=SimpleNamespace(description="d", timeframe="M15", bias="neutral"),
        outcome="pass",
        proposal=None,
        steps=(),
    )
    assert len(envelopes) == 1
    assert envelopes[0].type == "agent_event"
    assert envelopes[0].payload["run"]["steps"] == []


async def test_no_broadcaster_means_no_emission() -> None:
    broker = FakeBroker()
    _seed_rates(broker)

    def _detect(
        h4: Sequence[Bar],
        h1: Sequence[Bar],
        m15: Sequence[Bar],
        params: StrategyParams,
        *,
        m15_forming: bool = False,
    ) -> DetectorResult:
        return _setup_result()

    async def _pipeline(*args: Any, **kwargs: Any) -> StubSummary:
        return StubSummary(steps=(_step("technical", 0),))

    async def _trade(proposal: OrderProposal, price: float) -> OrderOutcome:
        raise AssertionError("unreachable")

    async def _no_sleep(_: float) -> None:
        return None

    scheduler = LiveScheduler(
        broker=broker,
        marker=InMemoryLoopMarker(),
        lifecycle=StubLifecycle(),  # type: ignore[arg-type]
        run_pipeline=_pipeline,  # type: ignore[arg-type]
        trade_fn=_trade,
        config=SchedulerConfig(stagger_s=0),
        detector=_detect,
        paused_fn=lambda: False,
        now_fn=lambda: NOW,
        calendar_fn=lambda: (),
        gate_probe_fn=lambda: (False, None),
        tick_fn=lambda: (ENTRY, ENTRY),
        sleep=_no_sleep,
    )
    await scheduler.run_cycle()  # must not raise without a broadcaster
    assert scheduler.records[-1].reason == "pass"


# ---------------------------------------------------------------------------
# position_update on lifecycle transitions (lifecycle hook)
# ---------------------------------------------------------------------------


def _position(ticket: int) -> PositionData:
    return PositionData(
        ticket=ticket,
        symbol=GOLD,
        side="long",
        volume=1.0,
        price_open=ENTRY,
        sl=ENTRY - 3.0,
        tp=ENTRY + 20.0,
        time_ms=NOW_MS - 3_600_000,
        profit=0.0,
        swap=0.0,
    )


def _wednesday_noon() -> datetime:
    return datetime(2026, 9, 16, 12, 0, tzinfo=UTC)


async def _seed_open(store: InMemoryTradeStore, ticket: str) -> None:
    await store.record_open(
        ticket,
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=ENTRY - 3.0,
        tp=ENTRY + 20.0,
        opened_at_ms=NOW_MS - 3_600_000,
        session="london",
        setup_id="setup-1",
        agent_run_id="run-1",
        risk_inputs={"entryAtr": 2.0},
        reason="test-open",
    )


_POSITION_KEYS = {
    "id",
    "direction",
    "lots",
    "entry",
    "sl",
    "tp",
    "openedAt",
    "currentPrice",
    "pnl",
    "pnlPct",
}


async def test_position_update_on_modify_and_close() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")
    broker.open_positions = [_position(101)]
    broadcaster = Broadcaster()
    sub = broadcaster.subscribe()
    manager = LifecycleManager(store, broker, broadcaster=broadcaster)

    result = await manager.run_cycle(
        prices={GOLD: (ENTRY + 3.0, ENTRY + 3.0)},
        now_ms=NOW_MS,
        now_utc=_wednesday_noon(),
    )
    assert result.modified == ("101",)

    updates = [e for e in _drain(broadcaster, sub) if e.type == "position_update"]
    assert len(updates) == 1
    positions = updates[0].payload["positions"]
    assert len(positions) == 1
    assert set(positions[0]) == _POSITION_KEYS
    assert positions[0]["id"] == "101"
    assert positions[0]["direction"] == "long"

    # Quiet cycle (hold only) emits nothing.
    held = await manager.run_cycle(
        prices={GOLD: (ENTRY + 3.0, ENTRY + 3.0)},
        now_ms=NOW_MS + 5_000,
        now_utc=_wednesday_noon(),
    )
    assert held.held == ("101",)
    assert [e for e in _drain(broadcaster, sub) if e.type == "position_update"] == []

    # Broker close resolves the leg and emits again (no open positions left).
    broker.open_positions = []
    from app.broker.base import DealData

    broker.deals = [
        DealData(
            ticket=50101,
            position_id=101,
            symbol=GOLD,
            side="long",
            volume=1.0,
            price=ENTRY + 6.0,
            profit=600.0,
            time_ms=NOW_MS + 8_000,
        )
    ]
    closed = await manager.run_cycle(
        prices={GOLD: (ENTRY + 6.0, ENTRY + 6.0)},
        now_ms=NOW_MS + 10_000,
        now_utc=_wednesday_noon(),
    )
    assert closed.broker_closed == ("101",)
    updates = [e for e in _drain(broadcaster, sub) if e.type == "position_update"]
    assert len(updates) == 1
    assert updates[0].payload["positions"] == []


async def test_position_update_on_adopt() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    broker.open_positions = [_position(777)]
    broadcaster = Broadcaster()
    sub = broadcaster.subscribe()
    manager = LifecycleManager(store, broker, broadcaster=broadcaster)

    result = await manager.run_cycle(
        prices={GOLD: (ENTRY + 1.0, ENTRY + 1.0)},
        now_ms=NOW_MS,
        now_utc=_wednesday_noon(),
    )
    assert result.adopted == ("777",)
    updates = [e for e in _drain(broadcaster, sub) if e.type == "position_update"]
    assert len(updates) == 1
    assert updates[0].payload["positions"][0]["id"] == "777"


# ---------------------------------------------------------------------------
# account_snapshot on every fold, throttled at the fan-out (equity hook)
# ---------------------------------------------------------------------------


def _registry() -> SymbolRegistry:
    registry = SymbolRegistry(SymbolMap(gold=GOLD, dxy="USDX."))
    registry.set_spec(make_spec(GOLD))
    return registry


_ACCOUNT_KEYS = {
    "balance",
    "equity",
    "openRiskPct",
    "dailyPnl",
    "dailyLossCapPct",
    "drawdownPct",
    "drawdownGatePct",
    "openRiskCapPct",
}


async def test_account_snapshot_throttled_at_fan_out_not_engine() -> None:
    broadcaster = Broadcaster()
    sub = broadcaster.subscribe()
    engine = EquityEngine(
        _registry(), broadcaster=broadcaster, account_snapshot_throttle_ms=2000
    )
    engine.set_baseline(100_000.0)
    engine.set_positions(
        [ManagedPosition(ticket=1, symbol=GOLD, side="long", volume=1.0, price_open=2000.0)]
    )

    engine.on_tick(symbol=GOLD, bid=2001.0, ask=2001.0, timestamp_ms=0)
    assert engine.equity == 100_100.0
    assert len([e for e in _drain(broadcaster, sub) if e.type == "account_snapshot"]) == 1

    # Fold still runs every tick (equity moves) but the publish is throttled.
    engine.on_tick(symbol=GOLD, bid=2002.0, ask=2002.0, timestamp_ms=1_000)
    assert engine.equity == 100_200.0
    assert [e for e in _drain(broadcaster, sub) if e.type == "account_snapshot"] == []

    engine.on_tick(symbol=GOLD, bid=2003.0, ask=2003.0, timestamp_ms=2_000)
    assert engine.equity == 100_300.0
    snapshots = [e for e in _drain(broadcaster, sub) if e.type == "account_snapshot"]
    assert len(snapshots) == 1
    payload = snapshots[0].payload
    assert set(payload["account"]) == _ACCOUNT_KEYS
    assert payload["account"]["balance"] == 100_000.0
    assert payload["account"]["equity"] == 100_300.0
    assert payload["formingCandle"] is None
    assert payload["lastCompletedCandle"] is None


async def test_equity_without_broadcaster_folds_silently() -> None:
    engine = EquityEngine(_registry())
    engine.set_baseline(10_000.0)
    snap = engine.on_tick(symbol=GOLD, bid=2000.0, ask=2000.0, timestamp_ms=0)
    assert snap.equity == 10_000.0


# ---------------------------------------------------------------------------
# slow-client bounded-drop guarantee stays intact
# ---------------------------------------------------------------------------


async def test_slow_client_drop_guarantee_intact() -> None:
    broadcaster = Broadcaster(queue_size=2)
    slow = broadcaster.subscribe()
    fast = broadcaster.subscribe()

    for index in range(5):
        broadcaster.publish(
            build_account_snapshot_envelope(balance=100_000.0, equity=100_000.0 + index)
        )

    # Two slots each filled the queues; the remaining three dropped on both.
    assert broadcaster.dropped_events() == 6
    assert slow.qsize == 2
    assert fast.qsize == 2
    # The publisher was never blocked and every other subscriber still got data.
    assert slow.get_nowait() is not None
    assert fast.get_nowait() is not None


async def test_emit_helpers_use_bounded_publish_and_never_raise() -> None:
    broadcaster = Broadcaster(queue_size=1)
    sub = broadcaster.subscribe()

    emit_position_update(broadcaster, [])
    assert broadcaster.dropped_events() == 0
    # Queue full now: further helper emissions drop instead of raising.
    emit_position_update(broadcaster, [])
    emit_position_update(broadcaster, [])
    assert broadcaster.dropped_events() == 2
    assert sub.qsize == 1


async def test_broadcaster_types_unchanged() -> None:
    assert Broadcaster().subscriber_count == 0
    envelope = StreamEventEnvelope(type="tick", payload={})
    assert envelope.type == "tick"
