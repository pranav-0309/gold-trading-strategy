"""Startup recovery tests: crash-mid-position reconcile + stale-marker reclaim.

``app/live/recovery.py`` runs before the scheduler starts (plan §9.1, §12):
MT5 positions vs open-leg ``trades`` → matched (resume), adopted
(externally-opened), missing (resolved via ``deals_by_time`` or
``unknown-exit``); a stale pipeline marker is reclaimed per the Phase 4
guard; broker-down-at-boot yields lifecycle-only entry-halt with a retry
backoff. Fakes only — no live MT5, no network, no keys.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from app.broker.base import BrokerUnavailable, DealData, PositionData
from app.broker.fake import FakeBroker
from app.db.models import LoopStateDoc, RuntimeStateDoc
from app.live.lifecycle import InMemoryTradeStore
from app.live.recovery import RecoveryConfig, recover
from app.services.broadcaster import Broadcaster

GOLD = "XAUUSD-VIP"
ENTRY = 2650.0
ATR = 2.0
LONG_SL = ENTRY - 3.0
LONG_TP = 2670.0
NOW = 1_755_000_000_000


def _wednesday_noon() -> datetime:
    return datetime(2026, 9, 16, 12, 0, tzinfo=UTC)


def _position(
    ticket: int,
    *,
    side: Literal["long", "short"] = "long",
    price_open: float = ENTRY,
) -> PositionData:
    return PositionData(
        ticket=ticket,
        symbol=GOLD,
        side=side,
        volume=1.0,
        price_open=price_open,
        sl=LONG_SL,
        tp=LONG_TP,
        time_ms=NOW - 3_600_000,
        profit=0.0,
        swap=0.0,
    )


def _deal(ticket: int, *, price: float, profit: float) -> DealData:
    return DealData(
        ticket=ticket + 50_000,
        position_id=ticket,
        symbol=GOLD,
        side="long",
        volume=1.0,
        price=price,
        profit=profit,
        time_ms=NOW - 60_000,
    )


class FakeRuntimeState:
    """Structural stand-in for ``RuntimeStateService`` (no Mongo)."""

    def __init__(self, state: RuntimeStateDoc | None = None) -> None:
        self._state = state if state is not None else RuntimeStateDoc()
        self.loaded = False
        self.released: list[str] = []

    async def load(self) -> None:
        self.loaded = True

    async def snapshot(self) -> RuntimeStateDoc:
        return self._state.model_copy()

    async def release_pipeline_run(self, run_id: str) -> None:
        if self._state.pipelineRunId == run_id:
            self._state.pipelineRunId = None
            self._state.pipelineClaimedAt = None
            self.released.append(run_id)


class FakeLoopState:
    """Structural stand-in for ``LoopStateRepository`` (no Mongo)."""

    def __init__(self, marker: LoopStateDoc | None = None) -> None:
        self._marker = marker if marker is not None else LoopStateDoc()

    async def get(self) -> LoopStateDoc:
        return self._marker.model_copy()


async def _seed_open(
    store: InMemoryTradeStore,
    ticket: str,
    *,
    opened_at_ms: int = NOW - 3_600_000,
) -> None:
    await store.record_open(
        ticket,
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=LONG_SL,
        tp=LONG_TP,
        opened_at_ms=opened_at_ms,
        session="london",
        setup_id="setup-1",
        agent_run_id="run-1",
        risk_inputs={"entryAtr": ATR},
        reason="test-open",
    )


def _prices(bid: float) -> dict[str, tuple[float, float]]:
    return {GOLD: (bid, bid)}


# ---------------------------------------------------------------------------
# crash-mid-position fixtures: matched / adopted / resolved counts
# ---------------------------------------------------------------------------


async def test_crash_mid_position_counts() -> None:
    store, broker = InMemoryTradeStore(), FakeBroker()
    await _seed_open(store, "101")  # still in MT5 → matched
    await _seed_open(store, "102")  # gone, matching deal → deal-closed
    await _seed_open(store, "103")  # gone, no deal → unknown-exit
    broker.open_positions = [_position(101)]
    broker.open_positions.append(
        PositionData(
            ticket=104,
            symbol=GOLD,
            side="long",
            volume=1.0,
            price_open=ENTRY,
            sl=LONG_SL,
            tp=LONG_TP,
            time_ms=NOW - 60_000,
            profit=0.0,
            swap=0.0,
        )
    )
    broker.deals = [_deal(102, price=ENTRY + 1.0, profit=100.0)]
    broadcaster = Broadcaster()
    sub = broadcaster.subscribe()

    result = await recover(
        runtime=FakeRuntimeState(),
        loop_state=FakeLoopState(),
        store=store,
        broker=broker,
        now_ms=NOW,
        now_utc=_wednesday_noon(),
        prices=_prices(ENTRY),
        broadcaster=broadcaster,
    )

    assert result.broker_reachable is True
    assert result.entry_halt is False
    assert result.matched == 1
    assert result.adopted == ("104",)
    assert result.deal_closed == ("102",)
    assert result.unknown_exits == ("103",)
    open_tickets = {leg["ticket"] for leg in await store.list_open()}
    assert open_tickets == {"101", "104"}
    adopted_leg = await store.get_by_ticket("104")
    assert adopted_leg is not None
    assert adopted_leg["externallyOpened"] is True
    deal_leg = await store.get_by_ticket("102")
    assert deal_leg is not None
    assert deal_leg["status"] == "closed"
    assert deal_leg["closeReason"] == "broker-close"
    unknown_leg = await store.get_by_ticket("103")
    assert unknown_leg is not None
    assert unknown_leg["closeReason"] == "unknown-exit"
    event = sub.get_nowait()
    assert event is not None
    assert event.type == "loop_recovered"
    assert event.payload["matched"] == 1
    assert event.payload["adopted"] == 1


async def test_empty_boot_recovers_cleanly() -> None:
    broadcaster = Broadcaster()
    result = await recover(
        runtime=FakeRuntimeState(),
        loop_state=FakeLoopState(),
        store=InMemoryTradeStore(),
        broker=FakeBroker(),
        now_ms=NOW,
        now_utc=_wednesday_noon(),
        prices=_prices(ENTRY),
        broadcaster=broadcaster,
    )
    assert result.matched == 0
    assert result.adopted == ()
    assert result.broker_reachable is True
    assert result.entry_halt is False


# ---------------------------------------------------------------------------
# stale pipeline marker reclaim (Phase 4 guard)
# ---------------------------------------------------------------------------


async def test_stale_pipeline_marker_reclaimed() -> None:
    stale_at = NOW - RecoveryConfig().stale_after_ms - 1
    runtime = FakeRuntimeState(RuntimeStateDoc(pipelineRunId="run-old", pipelineClaimedAt=stale_at))
    result = await recover(
        runtime=runtime,
        loop_state=FakeLoopState(),
        store=InMemoryTradeStore(),
        broker=FakeBroker(),
        now_ms=NOW,
        now_utc=_wednesday_noon(),
        prices=_prices(ENTRY),
    )
    assert result.stale_marker_reclaimed is True
    assert runtime.released == ["run-old"]
    assert (await runtime.snapshot()).pipelineRunId is None


async def test_fresh_pipeline_marker_kept() -> None:
    runtime = FakeRuntimeState(
        RuntimeStateDoc(pipelineRunId="run-live", pipelineClaimedAt=NOW - 1_000)
    )
    result = await recover(
        runtime=runtime,
        loop_state=FakeLoopState(),
        store=InMemoryTradeStore(),
        broker=FakeBroker(),
        now_ms=NOW,
        now_utc=_wednesday_noon(),
        prices=_prices(ENTRY),
    )
    assert result.stale_marker_reclaimed is False
    assert runtime.released == []
    assert (await runtime.snapshot()).pipelineRunId == "run-live"


# ---------------------------------------------------------------------------
# broker-down-at-boot → lifecycle-only entry-halt with backoff retry
# ---------------------------------------------------------------------------


async def test_broker_down_at_boot_entry_halt() -> None:
    store = InMemoryTradeStore()
    await _seed_open(store, "101")
    broker = FakeBroker()
    broker.fail_with["positions"] = BrokerUnavailable("terminal gone")
    broadcaster = Broadcaster()
    sub = broadcaster.subscribe()

    result = await recover(
        runtime=FakeRuntimeState(),
        loop_state=FakeLoopState(),
        store=store,
        broker=broker,
        now_ms=NOW,
        now_utc=_wednesday_noon(),
        prices=_prices(ENTRY),
        broadcaster=broadcaster,
    )

    assert result.broker_reachable is False
    assert result.entry_halt is True
    assert result.lifecycle_only is True
    assert result.retry_after_s == RecoveryConfig().boot_retry_backoff_s
    # Nothing resolved while blind: the open leg stays open for the retry.
    assert {leg["ticket"] for leg in await store.list_open()} == {"101"}
    event = sub.get_nowait()
    assert event is not None
    assert event.type == "loop_recovered"
    assert event.payload["broker_reachable"] is False


# ---------------------------------------------------------------------------
# paused-at-boot (kill-switch): flatten + full halt, lifecycle owns it
# ---------------------------------------------------------------------------


async def test_paused_at_boot_flattens_and_halts() -> None:
    store = InMemoryTradeStore()
    await _seed_open(store, "101")
    broker = FakeBroker()
    broker.open_positions = [_position(101)]
    runtime = FakeRuntimeState(RuntimeStateDoc(systemState="paused"))

    result = await recover(
        runtime=runtime,
        loop_state=FakeLoopState(),
        store=store,
        broker=broker,
        now_ms=NOW,
        now_utc=_wednesday_noon(),
        prices=_prices(ENTRY),
    )

    assert result.paused is True
    assert result.entry_halt is True
    assert broker.open_positions == []
    assert broker.closed_tickets == [101]
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["status"] == "closed"
    assert leg["closeReason"] == "kill-switch"
