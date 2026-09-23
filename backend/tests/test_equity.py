"""Equity engine tests (Phase 5 plan §8, §12 "Equity engine" row).

Three layers, no live MT5 / network / keys:

* tick-fold arithmetic vs hand-computed floating (exit-side prices);
* throttle: no write within the interval, write on every lifecycle event;
* reconcile corrects the baseline and feeds ``observe_equity``;
* drift detector fires on crafted divergence.
"""

from __future__ import annotations

from typing import Literal

import pytest

from app.broker.base import AccountData, PositionData
from app.broker.fake import FakeBroker, make_spec
from app.broker.symbols import SymbolMap, SymbolRegistry
from app.live.equity import EquityEngine, ManagedPosition

GOLD = "XAUUSD-VIP"


def make_registry(contract_size: float = 100.0) -> SymbolRegistry:
    registry = SymbolRegistry(symbol_map=SymbolMap(gold=GOLD, dxy="USDX."))
    registry.set_spec(make_spec(GOLD, contract_size=contract_size))
    return registry


def make_engine(**kwargs: float) -> EquityEngine:
    return EquityEngine(make_registry(), **kwargs)  # type: ignore[arg-type]


class MemoryWriter:
    """In-memory equity_curve double: records appended docs."""

    def __init__(self) -> None:
        self.docs: list[object] = []

    async def append(self, doc: object) -> None:
        self.docs.append(doc)


class StubRuntime:
    """Runtime-state double recording ``observe_equity`` calls."""

    def __init__(self, peak_equity: float = 0.0) -> None:
        self.observed: list[float] = []
        self._peak = peak_equity

    async def observe_equity(self, equity: float) -> None:
        self.observed.append(equity)
        self._peak = max(self._peak, equity)

    def drawdown_pct(self, equity: float) -> float:
        if self._peak <= 0:
            return 0.0
        return max(0.0, (self._peak - equity) / self._peak * 100)


def managed(
    ticket: int = 1,
    side: Literal["long", "short"] = "long",
    volume: float = 1.0,
    price_open: float = 2000.0,
    swap: float = 0.0,
) -> ManagedPosition:
    return ManagedPosition(
        ticket=ticket, symbol=GOLD, side=side, volume=volume, price_open=price_open, swap=swap
    )


def test_tick_fold_matches_hand_computed_floating() -> None:
    engine = make_engine()
    engine.set_baseline(100_000.0)
    engine.set_positions(
        [
            managed(ticket=1, side="long", volume=1.0, price_open=2000.0),
            managed(ticket=2, side="short", volume=0.5, price_open=2010.0),
        ]
    )

    snap = engine.on_tick(symbol=GOLD, bid=2005.0, ask=2005.4, timestamp_ms=1_000)

    # Long exits at bid: (2005 - 2000) * 1.0 * 100 = 500.
    # Short exits at ask: (2010 - 2005.4) * 0.5 * 100 = 230.
    assert snap.floating == pytest.approx(500.0 + 230.0)
    assert snap.swap_total == pytest.approx(0.0)
    assert snap.equity == pytest.approx(100_000.0 + 730.0)
    assert snap.balance == pytest.approx(100_000.0)


def test_tick_fold_includes_swap() -> None:
    engine = make_engine()
    engine.set_baseline(50_000.0)
    engine.set_positions([managed(ticket=1, volume=1.0, price_open=2000.0, swap=-12.5)])

    snap = engine.on_tick(symbol=GOLD, bid=2000.0, ask=2000.0, timestamp_ms=500)

    assert snap.floating == 0.0
    assert snap.swap_total == -12.5
    assert snap.equity == 50_000.0 - 12.5


def test_tick_for_unknown_symbol_keeps_last_equity() -> None:
    engine = make_engine()
    engine.set_baseline(10_000.0)
    engine.set_positions([managed(ticket=1, volume=1.0, price_open=2000.0)])
    first = engine.on_tick(symbol=GOLD, bid=2001.0, ask=2001.0, timestamp_ms=100)

    second = engine.on_tick(symbol="UNKNOWN", bid=999.0, ask=999.0, timestamp_ms=200)

    assert second.equity == first.equity


def test_missing_spec_position_contributes_zero() -> None:
    engine = make_engine()
    engine.set_baseline(10_000.0)
    engine.set_positions(
        [ManagedPosition(ticket=9, symbol="UNKNOWN", side="long", volume=5.0, price_open=100.0)]
    )

    snap = engine.on_tick(symbol=GOLD, bid=2000.0, ask=2000.0, timestamp_ms=100)

    assert snap.floating == 0.0
    assert snap.equity == 10_000.0


async def test_throttle_suppresses_writes_within_interval() -> None:
    engine = make_engine(persist_interval_s=5.0)
    engine.set_baseline(100_000.0)
    engine.on_tick(symbol=GOLD, bid=2000.0, ask=2000.0, timestamp_ms=0)
    writer = MemoryWriter()

    assert await engine.maybe_persist(writer, now_ms=0, drawdown_pct=0.0) is True
    assert len(writer.docs) == 1
    # 4.999s later: throttled, no write.
    assert await engine.maybe_persist(writer, now_ms=4_999, drawdown_pct=0.0) is False
    assert len(writer.docs) == 1
    # At exactly the interval: write allowed.
    assert await engine.maybe_persist(writer, now_ms=5_000, drawdown_pct=0.0) is True
    assert len(writer.docs) == 2


async def test_throttle_lifecycle_event_forces_write() -> None:
    engine = make_engine(persist_interval_s=60.0)
    engine.set_baseline(100_000.0)
    engine.on_tick(symbol=GOLD, bid=2000.0, ask=2000.0, timestamp_ms=0)
    writer = MemoryWriter()

    assert await engine.maybe_persist(writer, now_ms=0, drawdown_pct=0.0) is True
    assert (
        await engine.maybe_persist(writer, now_ms=1_000, lifecycle_event=True, drawdown_pct=0.0)
        is True
    )
    assert len(writer.docs) == 2
    first = writer.docs[0]
    second = writer.docs[1]
    assert getattr(first, "provenance", None) == "live"
    assert getattr(second, "provenance", None) == "live"


async def test_reconcile_corrects_baseline_and_feeds_runtime() -> None:
    engine = make_engine(drift_warn_pct=5.0)
    engine.set_baseline(100_000.0)
    engine.set_positions([managed(ticket=1, volume=1.0, price_open=2000.0)])
    engine.on_tick(symbol=GOLD, bid=2010.0, ask=2010.0, timestamp_ms=1_000)
    assert engine.equity == 101_000.0

    broker = FakeBroker()
    broker.specs[GOLD] = make_spec(GOLD)
    broker.account = AccountData(
        login=1, balance=99_000.0, equity=99_500.0, margin=0.0, currency="USD", server="t"
    )
    broker.open_positions = [
        PositionData(
            ticket=7,
            symbol=GOLD,
            side="short",
            volume=0.5,
            price_open=2020.0,
            sl=0.0,
            tp=0.0,
            time_ms=0,
            profit=0.0,
            swap=-5.0,
        )
    ]
    runtime = StubRuntime()
    writer = MemoryWriter()

    result = await engine.reconcile(broker, runtime, writer, now_ms=61_000)

    assert result.broker_balance == 99_000.0
    assert result.broker_equity == 99_500.0
    assert engine.balance == 99_000.0
    assert engine.equity == 99_500.0
    # Managed set rebuilt from broker truth.
    assert [p.ticket for p in engine.positions] == [7]
    # Runtime gates fed exactly once with broker equity.
    assert runtime.observed == [99_500.0]
    # Reconciled doc persisted with provenance.
    assert len(writer.docs) == 1
    assert getattr(writer.docs[0], "provenance", None) == "reconciled"
    assert result.warned is False


async def test_drift_detector_fires_on_crafted_divergence() -> None:
    engine = make_engine(drift_warn_pct=1.0)
    engine.set_baseline(100_000.0)
    engine.set_positions([managed(ticket=1, volume=1.0, price_open=2000.0)])
    # Live fold says 100_000 + (10 * 100) = 101_000.
    engine.on_tick(symbol=GOLD, bid=2010.0, ask=2010.0, timestamp_ms=1_000)

    broker = FakeBroker()
    broker.specs[GOLD] = make_spec(GOLD)
    # Broker truth 5% below the live fold → drift must fire.
    broker.account = AccountData(
        login=1, balance=100_000.0, equity=95_950.0, margin=0.0, currency="USD", server="t"
    )
    broker.open_positions = []
    runtime = StubRuntime()

    result = await engine.reconcile(broker, runtime, None, now_ms=61_000)

    assert result.warned is True
    assert engine.drift_warn is True
    assert engine.drift_count == 1
    assert engine.drift_pct is not None
    assert abs(engine.drift_pct - abs(101_000.0 - 95_950.0) / 95_950.0 * 100) < 1e-9
    # Baseline still corrected to broker truth even when drifted.
    assert engine.equity == 95_950.0
    assert runtime.observed == [95_950.0]


async def test_first_reconcile_establishes_baseline_without_drift_warning() -> None:
    """The first reconcile after boot must not warn: the live fold has no baseline yet.

    Production never calls ``set_baseline`` (only tests do), so the engine's
    equity starts at ``0.0``. Comparing that against broker truth reported a
    ~100% drift and logged "Equity drift above threshold" on every boot.
    """
    engine = make_engine(drift_warn_pct=1.0)
    engine.on_tick(symbol=GOLD, bid=2000.0, ask=2000.0, timestamp_ms=1_000)

    broker = FakeBroker()
    broker.specs[GOLD] = make_spec(GOLD)
    broker.account = AccountData(
        login=1, balance=99_000.0, equity=99_500.0, margin=0.0, currency="USD", server="t"
    )
    runtime = StubRuntime()

    first = await engine.reconcile(broker, runtime, None, now_ms=61_000)

    assert first.warned is False
    assert first.drift_pct == 0.0
    assert engine.drift_warn is False
    assert engine.drift_count == 0
    # The baseline is now established, so real divergence is still detected.
    broker.account = AccountData(
        login=1, balance=99_000.0, equity=95_000.0, margin=0.0, currency="USD", server="t"
    )
    second = await engine.reconcile(broker, runtime, None, now_ms=121_000)
    assert second.warned is True
    assert engine.drift_count == 1


async def test_small_drift_does_not_warn() -> None:
    engine = make_engine(drift_warn_pct=1.0)
    engine.set_baseline(100_000.0)
    engine.on_tick(symbol=GOLD, bid=2000.0, ask=2000.0, timestamp_ms=1_000)

    broker = FakeBroker()
    broker.specs[GOLD] = make_spec(GOLD)
    broker.account = AccountData(
        login=1, balance=100_000.0, equity=100_100.0, margin=0.0, currency="USD", server="t"
    )
    broker.open_positions = []
    runtime = StubRuntime()

    result = await engine.reconcile(broker, runtime, None, now_ms=61_000)

    assert result.warned is False
    assert engine.drift_warn is False
