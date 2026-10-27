"""Scheduler cycle tests: order, skip semantics, busy, pre-checks (plan §5.1/§5.4, §12).

``app/live/scheduler.py`` driven with a recording ``FakeBroker``, stub
lifecycle/detector/pipeline/trade doubles, and the in-memory loop marker only.
No live MT5, no network, no database, no keys. One test exercises the real
``orders.place_order`` trade path via ``make_orders_trade_fn`` (still
``FakeBroker``-only); the detector-verbatim test uses the real Phase 3
``evaluate`` on short windows.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import pytest

from app.broker.base import (
    Bar,
    BrokerUnavailable,
    MarketClosed,
    TransientIpcError,
)
from app.broker.fake import FakeBroker, make_spec
from app.broker.symbols import SymbolMap, SymbolRegistry
from app.db.models import DEFAULT_RISK_CONFIG
from app.forecast.interface import ForecastResult
from app.live.equity import EquityEngine
from app.live.lifecycle import CycleResult
from app.live.orders import GateSnapshot, OrderOutcome, OrderProposal
from app.live.parity import ParityResult
from app.live.scheduler import (
    InMemoryLoopMarker,
    LiveScheduler,
    SchedulerConfig,
    build_detector_proposal,
    make_orders_trade_fn,
)
from app.risk.session import BlockedWindow
from app.strategy.detector import DetectorResult, Setup
from app.strategy.params import StrategyParams
from app.timeframes import Timeframe

GOLD = "XAUUSD-VIP"
ENTRY = 2650.0
NOW = datetime(2026, 9, 16, 12, 0, tzinfo=UTC)  # Wednesday noon UTC: session open
ROLLOVER_NOW = datetime(2026, 9, 16, 21, 30, tzinfo=UTC)  # inside 21:00-22:00 GMT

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


class RecordingBroker(FakeBroker):
    """``FakeBroker`` that logs ``rates_from_pos`` call order (stagger check)."""

    def __init__(self) -> None:
        super().__init__()
        self.rates_calls: list[Timeframe] = []

    async def rates_from_pos(
        self, timeframe: Timeframe, count: int, start: int = 0
    ) -> list[Bar]:
        self.rates_calls.append(timeframe)
        return await super().rates_from_pos(timeframe, count, start)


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
        rsi=47.33,
    )


def _no_setup_result(*reasons: str) -> DetectorResult:
    return DetectorResult(bias="neutral", setup=None, reasons=reasons, atr=None)


@dataclass(frozen=True, slots=True)
class StubSummary:
    """Minimal ``PipelineResult``-shaped stub (structural, no pipeline import)."""

    run_id: str = "run-1"
    outcome: Literal["trade", "pass", "veto"] = "pass"
    reason: str | None = None
    proposal: Mapping[str, Any] | None = None


class PipelineBusyError(Exception):
    """Stub busy error: same name + ``setup_id`` as the real runner error."""

    def __init__(self, setup_id: str) -> None:
        super().__init__(f"pipeline busy: skipping setup {setup_id}")
        self.setup_id = setup_id


class RecordingDecisionLog:
    """DecisionLog double: records every scheduler scan row."""

    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    async def record(self, **kwargs: Any) -> None:
        self.records.append(kwargs)

    async def link_outcome(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class StubLifecycle:
    """Lifecycle double: logs calls, returns an empty pass."""

    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.calls = 0
        self.last_paused: bool | None = None
        self.last_prices: Mapping[str, tuple[float, float]] = {}

    async def run_cycle(
        self,
        *,
        prices: Mapping[str, tuple[float, float]],
        now_ms: int,
        now_utc: datetime,
        paused: bool = False,
    ) -> CycleResult:
        self.calls += 1
        self.last_paused = paused
        self.last_prices = dict(prices)
        self._events.append("lifecycle")
        return CycleResult()


class StubEquity:
    """Equity-fold double: logs ticks."""

    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.calls = 0

    def on_tick(
        self, *, symbol: str, bid: float, ask: float, timestamp_ms: int
    ) -> object:
        self.calls += 1
        self._events.append("equity")
        return None


def _detector_stub(
    events: list[str], result: DetectorResult
) -> Callable[[Sequence[Bar], Sequence[Bar], Sequence[Bar], StrategyParams], DetectorResult]:
    def _detect(
        h4: Sequence[Bar],
        h1: Sequence[Bar],
        m15: Sequence[Bar],
        params: StrategyParams,
        *,
        m15_forming: bool = False,
        event_windows: Sequence[tuple[int, int]] = (),
    ) -> DetectorResult:
        events.append("detector")
        assert m15_forming is False  # closed-bar discipline: forming never reaches here
        assert len(m15) > 0  # closed-bar windows only; forming bars never reach here
        return result

    return _detect


def _pipeline_stub(
    events: list[str], result: StubSummary | BaseException
) -> Callable[..., Awaitable[StubSummary]]:
    async def _run(*args: Any, **kwargs: Any) -> StubSummary:
        events.append("pipeline")
        if isinstance(result, BaseException):
            raise result
        return result

    return _run


def _trade_stub(
    events: list[str], outcome: OrderOutcome
) -> Callable[[OrderProposal, float], Awaitable[OrderOutcome]]:
    async def _trade(proposal: OrderProposal, current_price: float) -> OrderOutcome:
        events.append("trade")
        return outcome

    return _trade


def _stale_outcome() -> OrderOutcome:
    return OrderOutcome(
        status="entry-stale",
        setup_id="setup-1",
        run_id="run-1",
        ticket=None,
        reason="entry-stale",
        gate=None,
        attempts=0,
        comment="live-setup-1",
    )


async def _no_sleep(_: float) -> None:
    """Backoff/stagger replacement: cycles stay synchronous in tests."""
    return None


def _legacy_method() -> str:
    """Test default: the legacy LLM graph path, not the shipped detector_only."""
    return "multi_agent"


def _make(
    broker: FakeBroker,
    events: list[str],
    *,
    detector_result: DetectorResult | None = None,
    pipeline_result: StubSummary | BaseException | None = None,
    trade_outcome: OrderOutcome | None = None,
    paused: bool = False,
    now: datetime = NOW,
    calendar: Sequence[BlockedWindow] = (),
    gates: tuple[bool, str | None] = (False, None),
    tick: tuple[float, float] | None = (ENTRY, ENTRY),
    equity: StubEquity | EquityEngine | None = None,
    config: SchedulerConfig | None = None,
    stored_bars_fn: Callable[[Timeframe], Sequence[Bar]] | None = None,
    bars_sink_fn: Callable[[Timeframe, Sequence[Bar]], Awaitable[None]] | None = None,
    on_parity_mismatch: Callable[[ParityResult], Awaitable[None]] | None = None,
    method_fn: Callable[[], str] | None = _legacy_method,
    forecast_fn: Callable[..., Awaitable[ForecastResult]] | None = None,
    decision_log: Any | None = None,
    cooldown: Any | None = None,
) -> tuple[LiveScheduler, InMemoryLoopMarker, StubLifecycle]:
    marker = InMemoryLoopMarker()
    lifecycle = StubLifecycle(events)
    detector = _detector_stub(events, detector_result or _no_setup_result("no-level-touch"))
    pipeline = _pipeline_stub(events, pipeline_result or StubSummary())
    trade = _trade_stub(events, trade_outcome or _stale_outcome())
    scheduler = LiveScheduler(
        broker=broker,
        marker=marker,
        lifecycle=lifecycle,
        run_pipeline=pipeline,  # type: ignore[arg-type]
        trade_fn=trade,
        config=config or SchedulerConfig(stagger_s=0),
        detector=detector,
        paused_fn=lambda: paused,
        now_fn=lambda: now,
        calendar_fn=lambda: calendar,
        gate_probe_fn=lambda: gates,
        tick_fn=(lambda: tick),
        equity=equity,
        sleep=_no_sleep,
        stored_bars_fn=stored_bars_fn,
        bars_sink_fn=bars_sink_fn,
        on_parity_mismatch=on_parity_mismatch,
        method_fn=method_fn,
        forecast_fn=forecast_fn,
        decision_log=decision_log,
        cooldown=cooldown,
    )
    return scheduler, marker, lifecycle


# ---------------------------------------------------------------------------
# cycle order: heartbeat → poll → lifecycle-before-entries → scan → pipeline → equity
# ---------------------------------------------------------------------------


async def test_cycle_order_lifecycle_before_entries() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    equity = StubEquity(events)
    scheduler, marker, lifecycle = _make(
        broker, events, detector_result=_setup_result(), equity=equity
    )
    await scheduler.run_cycle()
    assert lifecycle.calls == 1
    assert marker.heartbeats[0].cycle == 1
    assert broker.rates_calls == ["M15", "H1", "H4"]  # staggered fixed order, no M5
    order = [event for event in events if event in ("lifecycle", "detector", "pipeline", "equity")]
    assert order == ["lifecycle", "detector", "pipeline", "equity"]
    assert equity.calls == 1


async def test_lifecycle_gets_the_cycle_start_quote() -> None:
    """The pass must see this cycle's quote, not the previous fold's mid.

    With no equity engine the fold never writes ``_last_price``; before this
    change the lifecycle got an empty price map on every cycle.
    """
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, lifecycle = _make(broker, events, tick=(ENTRY + 5.0, ENTRY + 6.0), equity=None)
    assert scheduler._last_price is None

    await scheduler.run_cycle()

    assert lifecycle.last_prices == {GOLD: (ENTRY + 5.0, ENTRY + 6.0)}


async def test_no_m15_close_runs_lifecycle_but_no_scan() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, lifecycle = _make(broker, events, detector_result=_setup_result())
    await scheduler.run_cycle()
    assert lifecycle.calls == 1
    assert "detector" in events
    events.clear()
    # Second cycle with identical polls: nothing newly closed → no scan.
    await scheduler.run_cycle()
    assert lifecycle.calls == 2
    assert "detector" not in events
    assert "pipeline" not in events


async def test_verbatim_detector_on_short_windows_reports_insufficient_data() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    marker = InMemoryLoopMarker()
    lifecycle = StubLifecycle(events)
    scheduler = LiveScheduler(
        broker=broker,
        marker=marker,
        lifecycle=lifecycle,
        run_pipeline=_pipeline_stub(events, StubSummary()),  # type: ignore[arg-type]
        trade_fn=_trade_stub(events, _stale_outcome()),
        config=SchedulerConfig(stagger_s=0),
        # No detector override: the Phase 3 entry point verbatim.
        paused_fn=lambda: False,
        now_fn=lambda: NOW,
        calendar_fn=lambda: (),
        gate_probe_fn=lambda: (False, None),
        tick_fn=lambda: (ENTRY, ENTRY),
        sleep=_no_sleep,
    )
    await scheduler.run_cycle()
    assert "pipeline" not in events  # insufficient data → no setup → no pipeline
    assert scheduler.records[-1].reason == "no-setup"
    assert "insufficient-data" in (scheduler.records[-1].detail or "")


# ---------------------------------------------------------------------------
# skip semantics: every reason recorded + counted
# ---------------------------------------------------------------------------


async def test_busy_setup_skipped_with_setup_id() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, marker, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=PipelineBusyError("M15@123"),
    )
    await scheduler.run_cycle()
    assert [record.reason for record in scheduler.records] == [
        "superseded",
        "pipeline-busy",
    ]
    (record,) = [record for record in scheduler.records if record.reason == "pipeline-busy"]
    assert record.setup_id is not None
    assert "M15@" in record.setup_id
    assert scheduler.status().skip_counts["pipeline-busy"] == 1
    assert marker.skip_count == 2
    assert "trade" not in events


async def test_precheck_paused_blocks_with_gate_id() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, marker, lifecycle = _make(
        broker, events, detector_result=_setup_result(), paused=True
    )
    await scheduler.run_cycle()
    assert lifecycle.calls == 1  # lifecycle still manages while entries halt
    assert lifecycle.last_paused is True  # kill-switch flatten path observed
    # Detector-first (§2.1): the scan runs, then the pre-check blocks the spend.
    assert "detector" in events
    assert "pipeline" not in events
    assert [record.reason for record in scheduler.records] == ["superseded", "paused"]
    record = scheduler.records[-1]
    assert record.reason == "paused"
    assert record.gate == "paused"
    assert record.setup_id is not None  # the detector identified the setup first
    assert scheduler.status().skip_counts["paused"] == 1
    assert marker.skip_count == 2


async def test_precheck_session_blocked_with_gate_id() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, _ = _make(
        broker, events, detector_result=_setup_result(), now=ROLLOVER_NOW
    )
    await scheduler.run_cycle()
    assert "detector" in events  # detector runs before the pre-check
    assert "pipeline" not in events
    record = scheduler.records[-1]
    assert record.reason == "session-blocked"
    assert record.gate == "session"


async def test_precheck_calendar_blocked_with_gate_id() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    window = BlockedWindow(
        start=datetime(2026, 9, 16, 11, 0, tzinfo=UTC),
        end=datetime(2026, 9, 16, 13, 0, tzinfo=UTC),
        reason="High-impact news: CPI [USD]",
    )
    scheduler, _, _ = _make(
        broker, events, detector_result=_setup_result(), calendar=(window,)
    )
    await scheduler.run_cycle()
    assert "detector" in events  # detector runs before the pre-check
    assert "pipeline" not in events
    record = scheduler.records[-1]
    assert record.reason == "calendar-blocked"
    assert record.gate == "calendar"
    assert "CPI" in (record.detail or "")


async def test_precheck_gates_tripped_blocks_with_gate_id() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, marker, _ = _make(
        broker, events, detector_result=_setup_result(), gates=(True, "daily_loss")
    )
    await scheduler.run_cycle()
    assert "detector" in events  # detector runs before the pre-check
    assert "pipeline" not in events
    assert "trade" not in events
    record = scheduler.records[-1]
    assert record.reason == "gates-tripped"
    assert record.gate == "daily_loss"
    assert marker.skip_count == 2


async def test_pass_veto_and_stale_are_first_class_records() -> None:
    for outcome, reason in (("pass", "pass"), ("veto", "veto")):
        events: list[str] = []
        broker = RecordingBroker()
        _seed_rates(broker)
        summary = StubSummary(outcome=outcome, reason=f"why-{outcome}")  # type: ignore[arg-type]
        scheduler, marker, _ = _make(
            broker, events, detector_result=_setup_result(), pipeline_result=summary
        )
        await scheduler.run_cycle()
        assert [record.reason for record in scheduler.records] == [
            "superseded",
            reason,
        ]
        record = scheduler.records[-1]
        assert record.reason == reason
        assert record.setup_id is not None
        assert scheduler.status().skip_counts[reason] == 1
        assert marker.skip_count == 2

    events = []
    broker = RecordingBroker()
    _seed_rates(broker)
    trade_summary = StubSummary(
        outcome="trade",
        run_id="run-9",
        proposal={"direction": "long", "entry": ENTRY, "sl": ENTRY - 5, "tp": ENTRY + 10,
                  "lots": 0.01},
    )
    scheduler, marker, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=trade_summary,
        trade_outcome=_stale_outcome(),
    )
    await scheduler.run_cycle()
    record = scheduler.records[-1]
    assert record.reason == "entry-stale"
    assert scheduler.status().skip_counts["entry-stale"] == 1
    assert marker.skip_count == 2


# ---------------------------------------------------------------------------
# poll taxonomy: idle-healthy, backoff-continue, halt signal
# ---------------------------------------------------------------------------


async def test_market_closed_is_idle_healthy() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    broker.fail_with["rates_from_pos"] = MarketClosed("Market closed: no quotes")
    scheduler, _, lifecycle = _make(broker, events, detector_result=_setup_result())
    report = await scheduler.run_cycle()
    assert report.idle is True
    assert lifecycle.calls == 1  # weekend-flatten path still runs
    assert scheduler.entry_halt is False
    assert scheduler.records == []  # idle is not a skip
    assert "pipeline" not in events


async def test_transient_ipc_backoff_continues() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    broker.fail_with["rates_from_pos"] = TransientIpcError("IPC failure: timeout")
    scheduler, _, lifecycle = _make(broker, events, detector_result=_setup_result())
    report = await scheduler.run_cycle()
    assert report.idle is False
    assert lifecycle.calls == 1
    assert scheduler.entry_halt is False
    assert scheduler.records == []


async def test_unavailable_n_consecutive_halts_entries_but_keeps_managing() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    config = SchedulerConfig(stagger_s=0, max_unavailable_cycles=2)
    scheduler, _, lifecycle = _make(
        broker, events, detector_result=_setup_result(), config=config
    )
    broker.fail_with["rates_from_pos"] = BrokerUnavailable("Terminal unavailable")
    await scheduler.run_cycle()
    assert scheduler.entry_halt is False
    await scheduler.run_cycle()
    assert scheduler.entry_halt is True
    assert scheduler.halt_reason == "broker-unavailable"
    assert scheduler.status().state == "halted"
    # Recovery: polls work again, setup fires, but entries stay halted;
    # lifecycle keeps managing every cycle.
    del broker.fail_with["rates_from_pos"]
    events.clear()
    await scheduler.run_cycle()
    assert lifecycle.calls == 3
    assert "pipeline" not in events
    assert [record.reason for record in scheduler.records] == [
        "superseded",
        "entry-halted",
    ]


# ---------------------------------------------------------------------------
# trade path via orders.py + equity fold + stop/start
# ---------------------------------------------------------------------------


def _healthy_gates() -> GateSnapshot:
    return GateSnapshot(
        equity=100_000.0,
        spec=make_spec(GOLD),
        now=NOW,
        config=DEFAULT_RISK_CONFIG,
        day_baseline=100_000.0,
        peak_equity=100_000.0,
    )


async def test_trade_flows_to_orders_with_setup_comment() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    broker.order_rejection = None  # fills succeed
    marker = InMemoryLoopMarker()
    lifecycle = StubLifecycle(events)
    trade_fn = make_orders_trade_fn(broker, _healthy_gates)
    # First cycle has no tick folded yet (fold is step 7, trade is step 6),
    # so the entry prices off the last M15 close: ENTRY+1 on the seeded series.
    proposal = {"direction": "long", "entry": ENTRY + 1, "sl": ENTRY + 1 - 5.0,
                "tp": ENTRY + 1 + 10.0, "lots": 0.01}
    summary = StubSummary(outcome="trade", run_id="run-7", proposal=proposal)
    scheduler = LiveScheduler(
        broker=broker,
        marker=marker,
        lifecycle=lifecycle,
        run_pipeline=_pipeline_stub(events, summary),  # type: ignore[arg-type]
        trade_fn=trade_fn,
        config=SchedulerConfig(stagger_s=0),
        detector=_detector_stub(events, _setup_result()),
        paused_fn=lambda: False,
        now_fn=lambda: NOW,
        calendar_fn=lambda: (),
        gate_probe_fn=lambda: (False, None),
        tick_fn=lambda: (ENTRY, ENTRY),
        sleep=_no_sleep,
        method_fn=lambda: "multi_agent",
    )
    await scheduler.run_cycle()
    assert len(broker.orders_sent) == 1  # one scan per cycle: the latest close
    symbol, side, lots, _sl, _tp, comment = broker.orders_sent[0]
    assert (symbol, side, lots) == (GOLD, "long", 0.01)
    assert "M15" in comment  # setup id propagated as the idempotency comment
    assert [record.reason for record in scheduler.records] == [
        "superseded",
        "trade-filled",
    ]
    record = scheduler.records[-1]
    assert record.reason == "trade-filled"
    assert "ticket=" in (record.detail or "")
    assert marker.skip_count == 1  # the fill is not a skip; the supersede is


async def test_trade_rechecks_cooldown_after_the_pipeline() -> None:
    from app.live.cooldown import LossCooldown

    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    cooldown = LossCooldown()
    now_ms = int(NOW.timestamp() * 1000)

    async def _pipeline(*args: Any, **kwargs: Any) -> StubSummary:
        # A loss lands while the pipeline is running.
        cooldown.record_close("long", now_ms, -1.0)
        return _trade_proposal_summary()

    scheduler = LiveScheduler(
        broker=broker,
        marker=InMemoryLoopMarker(),
        lifecycle=StubLifecycle(events),
        run_pipeline=_pipeline,
        trade_fn=_trade_stub(events, _fill_outcome()),
        config=SchedulerConfig(stagger_s=0),
        detector=_detector_stub(events, _setup_result()),
        paused_fn=lambda: False,
        now_fn=lambda: NOW,
        calendar_fn=lambda: (),
        gate_probe_fn=lambda: (False, None),
        tick_fn=lambda: (ENTRY, ENTRY),
        sleep=_no_sleep,
        method_fn=lambda: "multi_agent",
        cooldown=cooldown,
    )

    report = await scheduler.run_cycle()

    assert "trade" not in events
    assert report.decisions[-1].reason == "post-loss-cooldown"
    assert report.decisions[-1].gate == "post-loss-cooldown"


async def test_decision_log_records_scan_and_fill() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    log = RecordingDecisionLog()
    scheduler, _, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=_trade_proposal_summary(),
        trade_outcome=_fill_outcome(),
        decision_log=log,
    )

    await scheduler.run_cycle()

    filled = [row for row in log.records if row["reason"] == "trade-filled"]
    assert len(filled) == 1
    row = filled[0]
    assert row["setup_id"] is not None and row["setup_id"].startswith("M15@")
    assert row["context"]["direction"] == "long"
    assert row["context"]["traded"] is True
    assert row["context"]["trade_id"] == "777"
    assert isinstance(row["context"]["rsi"], float)
    assert row["context"]["rsi"] == 47.33
    assert row["context"]["touchedLevel"] == ENTRY


async def test_decision_log_records_a_no_setup_scan() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    log = RecordingDecisionLog()
    scheduler, _, _ = _make(
        broker,
        events,
        detector_result=_no_setup_result("no-level-touch"),
        decision_log=log,
    )

    await scheduler.run_cycle()

    no_setup = [row for row in log.records if row["reason"] == "no-setup"]
    assert len(no_setup) == 1
    assert no_setup[0]["setup_id"] is None
    assert no_setup[0]["context"]["symbol"] == GOLD


async def test_equity_tick_fold_on_real_engine() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    registry = SymbolRegistry(SymbolMap(gold=GOLD, dxy="USDX."))
    registry.set_spec(make_spec(GOLD))
    engine = EquityEngine(registry)
    engine.set_baseline(100_000.0)
    scheduler, _, _ = _make(
        broker, events, detector_result=_setup_result(), equity=engine
    )
    await scheduler.run_cycle()
    assert scheduler.status().equity_folds == 1
    assert engine.equity == 100_000.0  # no positions: fold is the baseline


async def test_stop_halts_entries_and_start_resumes() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, lifecycle = _make(
        broker, events, detector_result=_setup_result()
    )
    scheduler.stop("operator drill")
    assert scheduler.status().state == "stopped"
    # Fresh bars each cycle so the scan would trigger if entries were allowed.
    await scheduler.run_cycle()
    assert lifecycle.calls == 1
    assert "pipeline" not in events
    scheduler.start()
    assert scheduler.status().state == "running"
    # Continue the M15 chain with no skipped slots (a jump would trip the
    # gap rule and pause the timeframe by design): new close → scan → pipeline.
    broker.rates["M15"] = _series(1_700_000_000 + 2 * _M15_STEP, _M15_STEP, 3)
    await scheduler.run_cycle()
    assert "pipeline" in events


async def test_run_forever_stops_after_max_cycles() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, lifecycle = _make(broker, events)
    await scheduler.run_forever(max_cycles=3)
    assert lifecycle.calls == 3
    assert scheduler.cycle == 3


# ---------------------------------------------------------------------------
# multi-scan: intermediate closes superseded with explicit rows, latest scanned
# ---------------------------------------------------------------------------


async def test_intermediate_closes_superseded_latest_scanned() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    summary = StubSummary(outcome="pass", reason="why-pass")
    scheduler, marker, _ = _make(
        broker, events, detector_result=_setup_result(), pipeline_result=summary
    )
    report = await scheduler.run_cycle()
    assert report.detector_ran is True
    assert events.count("detector") == 1  # one scan: the latest close only
    assert events.count("pipeline") == 1
    assert [record.reason for record in report.decisions] == ["superseded", "pass"]
    superseded, scanned = report.decisions
    assert superseded.setup_id is not None
    assert scanned.setup_id is not None
    assert superseded.setup_id != scanned.setup_id
    assert superseded.detail == f"superseded by {scanned.setup_id}"
    assert marker.skip_count == 2


# ---------------------------------------------------------------------------
# pipeline faults: timeouts recorded, unexpected errors propagate
# ---------------------------------------------------------------------------


async def test_pipeline_timeout_recorded_and_cycle_continues() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    # asyncio.TimeoutError is TimeoutError (3.11+): one clause covers both.
    assert asyncio.TimeoutError is TimeoutError
    scheduler, marker, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=TimeoutError("LLM request timed out"),
    )
    report = await scheduler.run_cycle()
    assert [record.reason for record in report.decisions] == [
        "superseded",
        "pipeline-timeout",
    ]
    record = report.decisions[-1]
    assert record.setup_id is not None
    assert "M15@" in record.setup_id
    assert scheduler.status().skip_counts["pipeline-timeout"] == 1
    assert marker.skip_count == 2
    # The loop stays alive: advance one M15 close and scan again, no restart.
    broker.rates["M15"].append(_bar(1_700_000_000 + 3 * _M15_STEP, close=ENTRY + 3))
    events.clear()
    report2 = await scheduler.run_cycle()
    assert [record.reason for record in report2.decisions] == ["pipeline-timeout"]
    assert scheduler.entry_halt is False
    assert "trade" not in events


async def test_pipeline_unexpected_error_propagates() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=RuntimeError("boom: wiring bug"),
    )
    with pytest.raises(RuntimeError, match="boom"):
        await scheduler.run_cycle()


# ---------------------------------------------------------------------------
# guarded seams: raising feeds degrade, never crash the task
# ---------------------------------------------------------------------------


async def test_gate_probe_error_fails_closed() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, marker, _ = _make(broker, events, detector_result=_setup_result())

    def _raising() -> tuple[bool, str | None]:
        raise RuntimeError("gate snapshot IPC down")

    scheduler._gate_probe_fn = _raising  # seam fault: must not crash the task
    report = await scheduler.run_cycle()
    assert "pipeline" not in events  # fail-closed: no spend without a probe answer
    assert [record.reason for record in report.decisions] == ["superseded", "probe-error"]
    assert "gate probe failed" in (report.decisions[-1].detail or "")
    assert marker.skip_count == 2


async def test_calendar_error_degrades_to_note() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    summary = StubSummary(outcome="pass", reason="why-pass")
    scheduler, _, _ = _make(
        broker, events, detector_result=_setup_result(), pipeline_result=summary
    )

    def _raising() -> Sequence[BlockedWindow]:
        raise RuntimeError("news cache unreachable")

    scheduler._calendar_fn = _raising  # seam fault: loud note, scan proceeds
    report = await scheduler.run_cycle()
    assert any("calendar" in note for note in report.poll_notes)
    assert [record.reason for record in report.decisions] == ["superseded", "pass"]
    assert "pipeline" in events


async def test_detector_receives_live_risk_switch_flags_each_scan() -> None:
    """The two UI detector switches resolve from the live risk config per scan.

    Flip the injected config between scans: a save must reach the next detector
    call with no restart, so ``allow_longs`` / ``counter_trend_enabled`` track
    the new values instead of the wiring-time ``StrategyParams``.
    """
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, _ = _make(broker, events, detector_result=_setup_result())

    seen: list[tuple[bool, bool]] = []

    def _capturing(
        h4: Sequence[Bar],
        h1: Sequence[Bar],
        m15: Sequence[Bar],
        params: StrategyParams,
        *,
        m15_forming: bool = False,
        event_windows: Sequence[tuple[int, int]] = (),
    ) -> DetectorResult:
        seen.append((params.allow_longs, params.counter_trend_enabled))
        return _setup_result()

    scheduler._detector = _capturing  # type: ignore[assignment]
    live = {"value": DEFAULT_RISK_CONFIG}
    scheduler._risk_config_fn = lambda: live["value"]

    await scheduler.run_cycle()
    live["value"] = DEFAULT_RISK_CONFIG.model_copy(
        update={"allowLongs": False, "counterTrendEnabled": True}
    )
    broker.rates["M15"].append(_bar(1_700_000_000 + 3 * _M15_STEP, close=ENTRY + 3))
    await scheduler.run_cycle()

    assert seen == [(True, False), (False, True)]


async def test_detector_error_recorded_and_cycle_continues() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, marker, _ = _make(broker, events, detector_result=_setup_result())
    healthy = scheduler._detector

    def _raising(
        h4: Sequence[Bar],
        h1: Sequence[Bar],
        m15: Sequence[Bar],
        params: StrategyParams,
        *,
        m15_forming: bool = False,
        event_windows: Sequence[tuple[int, int]] = (),
    ) -> DetectorResult:
        raise RuntimeError("detector regression")

    scheduler._detector = _raising  # per-cycle input fault, not a loop bug
    report = await scheduler.run_cycle()
    assert "pipeline" not in events
    assert [record.reason for record in report.decisions] == [
        "superseded",
        "detector-failed",
    ]
    assert marker.skip_count == 2
    assert scheduler.entry_halt is False
    # Next cycle with a healthy detector recovers without a restart.
    scheduler._detector = healthy
    broker.rates["M15"].append(_bar(1_700_000_000 + 3 * _M15_STEP, close=ENTRY + 3))
    report2 = await scheduler.run_cycle()
    assert [record.reason for record in report2.decisions] == ["pass"]


# ---------------------------------------------------------------------------
# bounded records, heartbeat tickets, stop validation, parity/status seams
# ---------------------------------------------------------------------------


async def test_records_ring_bounded_counts_cumulative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.live.scheduler.MAX_RECORDS", 3)
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, _ = _make(broker, events)  # default detector finds nothing
    await scheduler.run_cycle()
    assert [record.reason for record in scheduler.records] == ["superseded", "no-setup"]
    # Two fresh closes → two more rows; the ring keeps only the newest three.
    t0 = 1_700_000_000
    broker.rates["M15"].append(_bar(t0 + 3 * _M15_STEP, close=ENTRY + 3))
    broker.rates["M15"].append(_bar(t0 + 4 * _M15_STEP, close=ENTRY + 4))
    await scheduler.run_cycle()
    assert [record.reason for record in scheduler.records] == [
        "no-setup",
        "superseded",
        "no-setup",
    ]
    counts = scheduler.status().skip_counts
    assert counts == {"superseded": 2, "no-setup": 2}  # cumulative, never trimmed
    assert scheduler.status().total_decisions == 3


async def test_run_cycle_stamps_active_tickets() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    summary = StubSummary(outcome="pass", reason="why-pass")
    scheduler, marker, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=summary,
        # Two managed tickets here are about heartbeat stamping, not the cap.
        config=SchedulerConfig(stagger_s=0, max_open_positions=3),
    )
    await scheduler.run_cycle(active_tickets=["T-1", "T-2"])
    assert marker.heartbeats[0].active_tickets == ("T-1", "T-2")
    in_flight = [
        heartbeat
        for heartbeat in marker.heartbeats
        if heartbeat.in_flight_setup_id is not None
    ]
    assert len(in_flight) == 1
    assert in_flight[0].active_tickets == ("T-1", "T-2")
    # Default stays empty until the lifecycle wiring passes its managed list.
    await scheduler.run_cycle()
    assert marker.heartbeats[-1].active_tickets == ()


async def test_long_pipeline_run_refreshes_heartbeat_past_stall_window() -> None:
    """A completed setup stamps a fresh heartbeat so the stall watchdog stays quiet.

    An LLM pipeline run takes 30-300s, far beyond ``LOOP_STALL_MS`` (30s). The
    cleared in-flight heartbeat must carry the post-run wall clock; stamping the
    cycle-start time made the watchdog declare ``heartbeat-stale`` and restart
    the loop right after every setup.
    """
    clock = {"now": NOW}

    async def _slow_pipeline(*args: Any, **kwargs: Any) -> StubSummary:
        clock["now"] = NOW + timedelta(seconds=90)  # a real run's wall-clock cost
        return StubSummary(outcome="pass", reason="trader-pass")

    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler = LiveScheduler(
        broker=broker,
        marker=InMemoryLoopMarker(),
        lifecycle=StubLifecycle(events),
        run_pipeline=_slow_pipeline,
        trade_fn=_trade_stub(events, _stale_outcome()),
        config=SchedulerConfig(stagger_s=0),
        detector=_detector_stub(events, _setup_result()),
        now_fn=lambda: clock["now"],
        sleep=_no_sleep,
    )
    await scheduler.run_cycle()
    heartbeat_ms = scheduler.status().last_heartbeat_ms
    # The supervisor observes with the post-pipeline wall clock; the refreshed
    # heartbeat keeps the age inside the stall window.
    assert heartbeat_ms == int(clock["now"].timestamp() * 1000)
    assert int(clock["now"].timestamp() * 1000) - heartbeat_ms < 30_000


async def test_stop_strips_and_rejects_blank_reasons() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    # A setup-finding detector so the stopped cycle reaches the pre-check row.
    scheduler, _, _ = _make(broker, events, detector_result=_setup_result())
    with pytest.raises(ValueError, match="blank"):
        scheduler.stop("")
    with pytest.raises(ValueError, match="blank"):
        scheduler.stop("   ")
    assert scheduler.status().state == "running"  # rejected stops change nothing
    scheduler.stop("  operator drill  ")
    assert scheduler.status().state == "stopped"
    await scheduler.run_cycle()
    assert scheduler.records[-1].detail == "operator drill"


async def test_last_closed_times_and_streak_seams() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, _ = _make(broker, events)
    await scheduler.run_cycle()
    times = scheduler.last_closed_times()
    assert times["M15"] == 1_700_000_000 + _M15_STEP
    assert times["H1"] == 1_700_000_000 + 3600
    assert times["H4"] == 1_700_000_000 + 14400
    assert times["M5"] is None  # loop no longer polls M5; tracker support intact
    assert scheduler.unavailable_streak == 0
    assert scheduler.status().parity_mismatch_count == 0  # seam unwired: no-op
    broker.fail_with["rates_from_pos"] = BrokerUnavailable("terminal down")
    await scheduler.run_cycle()
    assert scheduler.unavailable_streak == 1


async def test_parity_mismatch_notes_counts_and_halts() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    callbacks: list[ParityResult] = []

    async def _on_mismatch(result: ParityResult) -> None:
        callbacks.append(result)

    scheduler, _, _ = _make(
        broker,
        events,
        config=SchedulerConfig(stagger_s=0, parity_halt_after=2),
        stored_bars_fn=lambda _tf: [_bar(1_700_000_000, close=ENTRY + 100.0)],
        on_parity_mismatch=_on_mismatch,
    )
    report = await scheduler.run_cycle()
    assert any("bar-parity-mismatch" in note for note in report.poll_notes)
    assert scheduler.status().parity_mismatch_count == 1
    assert len(callbacks) == 1
    assert scheduler.entry_halt is False
    # Second consecutive mismatch trips the entry halt.
    broker.rates["M15"].append(_bar(1_700_000_000 + 3 * _M15_STEP, close=ENTRY + 3))
    await scheduler.run_cycle()
    assert scheduler.entry_halt is True
    assert scheduler.halt_reason == "bar-parity-mismatch"
    assert scheduler.status().parity_mismatch_count == 2
    assert scheduler.status().state == "halted"


async def test_parity_reader_error_degrades_to_note() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)

    def _raising(_tf: Timeframe) -> Sequence[Bar]:
        raise RuntimeError("mongo down")

    scheduler, _, _ = _make(broker, events, stored_bars_fn=_raising)
    report = await scheduler.run_cycle()
    assert any("stored-bar read failed" in note for note in report.poll_notes)
    assert scheduler.status().parity_mismatch_count == 0
    assert scheduler.entry_halt is False


# ---------------------------------------------------------------------------
# polled-bar persistence sink (MT5 is the single H4 writer)
# ---------------------------------------------------------------------------


async def test_bars_sink_receives_only_newly_closed_bars() -> None:
    """The sink gets one call per promoting timeframe, closed bars only."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    seen: list[tuple[Timeframe, list[Bar]]] = []

    async def _sink(timeframe: Timeframe, bars: Sequence[Bar]) -> None:
        seen.append((timeframe, list(bars)))

    scheduler, _, _ = _make(broker, events, bars_sink_fn=_sink)
    await scheduler.run_cycle()

    # Each payload is that timeframe's closed prefix: never the forming bar,
    # never another timeframe's bars.
    assert seen == [
        ("M15", broker.rates["M15"][:-1]),
        ("H1", broker.rates["H1"][:-1]),
        ("H4", broker.rates["H4"][:-1]),
    ]
    assert broker.rates["H4"][-1] not in dict(seen)["H4"]


async def test_bars_sink_persists_the_closed_prefix_on_a_gap_cycle() -> None:
    """A gap poll must still persist its closed prefix or the hole is permanent.

    ``newly_closed`` stays empty on a gap so the detector pauses one cycle, but
    ``last_closed_time`` has already jumped the hole: no later poll will ever
    promote those bars again, so the closed prefix is the sink's only chance.
    """
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    seen: list[tuple[Timeframe, list[Bar]]] = []

    async def _sink(timeframe: Timeframe, bars: Sequence[Bar]) -> None:
        seen.append((timeframe, list(bars)))

    scheduler, _, _ = _make(broker, events, bars_sink_fn=_sink)
    await scheduler.run_cycle()  # cold start: seeds every closed bar
    seen.clear()

    # Synced poll: the chain grows by two closes behind the forming bar.
    broker.rates["M15"] = _series(1_700_000_000, _M15_STEP, 5)
    await scheduler.run_cycle()
    assert seen == [("M15", broker.rates["M15"][2:-1])]  # only newly closed

    seen.clear()
    # Gap poll: slots T0+4/5*STEP skipped, so the closed prefix spans the hole.
    broker.rates["M15"] = [_bar(1_700_000_000 + offset * _M15_STEP) for offset in (3, 6, 7)]
    report = await scheduler.run_cycle()

    assert report.detector_ran is False  # the gap rule pauses this timeframe
    assert seen == [("M15", broker.rates["M15"][:-1])]  # closed prefix, not newly
    assert broker.rates["M15"][-1] not in dict(seen)["M15"]  # forming excluded
    assert scheduler.last_closed_times()["M15"] == 1_700_000_000 + 6 * _M15_STEP
    assert any(note.startswith("gap: M15") for note in report.poll_notes)

    # The status stays "gap" on the duplicate polls that follow, but the
    # anchor no longer moves, so the prefix must not be re-sent (a 5s loop
    # would otherwise re-upsert the whole window until the next close).
    seen.clear()
    await scheduler.run_cycle()
    assert seen == []


async def test_bars_sink_failure_does_not_break_the_cycle() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    calls: list[Timeframe] = []

    async def _raising(timeframe: Timeframe, bars: Sequence[Bar]) -> None:
        calls.append(timeframe)
        raise RuntimeError("mongo down")

    scheduler, _, _ = _make(broker, events, bars_sink_fn=_raising)
    report = await scheduler.run_cycle()

    assert calls == ["M15", "H1", "H4"]  # every poll was attempted
    assert "detector" in events  # the scan still ran
    assert scheduler.status().state == "running"
    assert any(note.startswith("persist: H4") for note in report.poll_notes)


def test_config_rejects_bar_count_at_or_below_window() -> None:
    """A poll shorter than the retained window starves the cold-start seed.

    H4 only gains one closed bar per 4h, so a ``bar_count`` <= ``window_bars``
    leaves the EMA-50 under-seeded and the detector reads ``neutral-bias`` for
    days after every restart - the exact bug that blocked every setup live.
    """
    assert SchedulerConfig(bar_count=300, window_bars=200).bar_count == 300
    with pytest.raises(ValueError, match="must exceed window_bars"):
        SchedulerConfig(bar_count=100, window_bars=200)
    with pytest.raises(ValueError, match="must exceed window_bars"):
        SchedulerConfig(bar_count=200, window_bars=200)


async def test_cold_start_seeds_full_window_from_first_poll() -> None:
    """The first poll fills the whole retained window, not just ``bar_count - 1``.

    Regression for the missed 2026-09-22 12:30 setup: with a 100-bar poll the
    H4 window held 99 bars and the EMA-50 was still SMA-seeded, forcing
    ``ema-separation`` -> neutral. A poll that exceeds ``window_bars`` must
    leave the detector's H4 window at capacity on the very first cycle.
    """
    events: list[str] = []
    broker = RecordingBroker()
    # 250 closed H4 bars plus a forming bar; a 300-bar poll returns all of them.
    broker.rates["H4"] = _series(1_700_000_000, 14400, 251)
    broker.rates["H1"] = _series(1_700_000_000, 3600, 251)
    broker.rates["M15"] = _series(1_700_000_000, _M15_STEP, 251)
    seen: dict[str, int] = {}

    def _capture(
        h4: Sequence[Bar],
        h1: Sequence[Bar],
        m15: Sequence[Bar],
        params: StrategyParams,
        *,
        m15_forming: bool = False,
        event_windows: Sequence[tuple[int, int]] = (),
    ) -> DetectorResult:
        seen["h4"] = len(h4)
        seen["h1"] = len(h1)
        seen["m15"] = len(m15)
        return _no_setup_result("no-level-touch")

    scheduler, _, _ = _make(
        broker,
        events,
        config=SchedulerConfig(stagger_s=0, bar_count=300, window_bars=200),
    )
    scheduler._detector = _capture  # type: ignore[assignment]
    await scheduler.run_cycle()
    # Every retained window saturates at window_bars on the first scan.
    assert seen == {"h4": 200, "h1": 200, "m15": 200}


# ---------------------------------------------------------------------------
# P0-4: per-symbol position cap + per-setup dedup across restarts
# ---------------------------------------------------------------------------


def _fill_outcome(ticket: int = 777) -> OrderOutcome:
    return OrderOutcome(
        status="filled",
        setup_id="setup-1",
        run_id="run-1",
        ticket=ticket,
        reason=None,
        gate=None,
        attempts=1,
        comment="live-setup-1",
    )


def _reject_outcome() -> OrderOutcome:
    return OrderOutcome(
        status="rejected",
        setup_id="setup-1",
        run_id="run-1",
        ticket=None,
        reason="rejected",
        gate=None,
        attempts=1,
        comment="live-setup-1",
    )


def _trade_proposal_summary() -> StubSummary:
    return StubSummary(
        outcome="trade",
        run_id="run-9",
        proposal={
            "direction": "long",
            "entry": ENTRY + 1,
            "sl": ENTRY + 1 - 5.0,
            "tp": ENTRY + 1 + 10.0,
            "lots": 0.01,
        },
    )


def _forecast_result(point_last: float, last_close: float = ENTRY) -> ForecastResult:
    """Minimal successful ForecastResult with a single terminal point."""
    point = tuple([last_close - 0.5, point_last])
    return ForecastResult(
        success=True,
        model_id="timesfm-stub",
        timeframe="M15",
        symbol_gold=GOLD,
        symbol_dxy="USDX.",
        context_bars=32,
        horizon_bars=2,
        quantile_levels=(0.1, 0.5, 0.9),
        max_bar_time=1_700_000_900,
        last_closes=(last_close, 100.0),
        point=(point, (100.0, 100.0)),
    )


# --- P2-2 forecaster_only ----------------------------------------------------


async def test_forecaster_only_trades_on_threshold_matching_setup() -> None:
    """A terminal move clearing the threshold in the setup direction trades.

    The setup is ``long``; a terminal point well above +X% yields a ``long``
    forecast, so the proposal is built with no LLM call. The pipeline must
    never run — cost is zero.
    """
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    seen: list[OrderProposal] = []
    forecast_calls = {"n": 0}

    async def _forecast(*args: Any, **kwargs: Any) -> ForecastResult:
        forecast_calls["n"] += 1
        return _forecast_result(point_last=ENTRY + 5.0)  # ~0.19% ≫ 0.075%

    async def _trade(proposal: OrderProposal, current_price: float) -> OrderOutcome:
        events.append("trade")
        seen.append(proposal)
        return _fill_outcome()

    marker = InMemoryLoopMarker()
    scheduler = LiveScheduler(
        broker=broker,
        marker=marker,
        lifecycle=StubLifecycle(events),
        run_pipeline=_pipeline_stub(events, StubSummary()),  # type: ignore[arg-type]
        trade_fn=_trade,
        config=SchedulerConfig(stagger_s=0),
        detector=_detector_stub(events, _setup_result()),
        paused_fn=lambda: False,
        now_fn=lambda: NOW,
        calendar_fn=lambda: (),
        gate_probe_fn=lambda: (False, None),
        tick_fn=lambda: (ENTRY, ENTRY),
        sleep=_no_sleep,
        method_fn=lambda: "forecaster_only",
        forecast_fn=_forecast,
    )
    report = await scheduler.run_cycle()
    assert "pipeline" not in events  # zero LLM spend
    assert "trade" in events
    assert forecast_calls["n"] == 1
    assert [record.reason for record in report.decisions] == ["superseded", "trade-filled"]
    (proposal,) = seen
    assert proposal.method == "forecaster_only"
    assert proposal.direction == "long"


async def test_forecaster_only_passes_when_below_threshold() -> None:
    """A sub-threshold terminal move is a ``forecaster-pass`` skip, no trade."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)

    async def _forecast(*args: Any, **kwargs: Any) -> ForecastResult:
        return _forecast_result(point_last=ENTRY + 0.01)  # ~0.0004% < 0.075%

    scheduler = LiveScheduler(
        broker=broker,
        marker=InMemoryLoopMarker(),
        lifecycle=StubLifecycle(events),
        run_pipeline=_pipeline_stub(events, StubSummary()),  # type: ignore[arg-type]
        trade_fn=_trade_stub(events, _fill_outcome()),
        config=SchedulerConfig(stagger_s=0),
        detector=_detector_stub(events, _setup_result()),
        paused_fn=lambda: False,
        now_fn=lambda: NOW,
        calendar_fn=lambda: (),
        gate_probe_fn=lambda: (False, None),
        tick_fn=lambda: (ENTRY, ENTRY),
        sleep=_no_sleep,
        method_fn=lambda: "forecaster_only",
        forecast_fn=_forecast,
    )
    report = await scheduler.run_cycle()
    assert "pipeline" not in events and "trade" not in events
    assert [record.reason for record in report.decisions] == ["superseded", "forecaster-pass"]


async def test_forecaster_only_contradiction_passes() -> None:
    """A threshold-clearing forecast against the setup direction is skipped."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)

    async def _forecast(*args: Any, **kwargs: Any) -> ForecastResult:
        return _forecast_result(point_last=ENTRY - 5.0)  # short vs long setup

    scheduler = LiveScheduler(
        broker=broker,
        marker=InMemoryLoopMarker(),
        lifecycle=StubLifecycle(events),
        run_pipeline=_pipeline_stub(events, StubSummary()),  # type: ignore[arg-type]
        trade_fn=_trade_stub(events, _fill_outcome()),
        config=SchedulerConfig(stagger_s=0),
        detector=_detector_stub(events, _setup_result()),
        paused_fn=lambda: False,
        now_fn=lambda: NOW,
        calendar_fn=lambda: (),
        gate_probe_fn=lambda: (False, None),
        tick_fn=lambda: (ENTRY, ENTRY),
        sleep=_no_sleep,
        method_fn=lambda: "forecaster_only",
        forecast_fn=_forecast,
    )
    report = await scheduler.run_cycle()
    assert "trade" not in events
    assert [record.reason for record in report.decisions] == [
        "superseded",
        "forecaster-contradiction",
    ]


async def test_forecaster_only_fails_closed_on_forecast_error() -> None:
    """A raising forecast is a skip, never a trade (fail-closed)."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)

    async def _forecast(*args: Any, **kwargs: Any) -> ForecastResult:
        raise RuntimeError("timesfm down")

    scheduler = LiveScheduler(
        broker=broker,
        marker=InMemoryLoopMarker(),
        lifecycle=StubLifecycle(events),
        run_pipeline=_pipeline_stub(events, StubSummary()),  # type: ignore[arg-type]
        trade_fn=_trade_stub(events, _fill_outcome()),
        config=SchedulerConfig(stagger_s=0),
        detector=_detector_stub(events, _setup_result()),
        paused_fn=lambda: False,
        now_fn=lambda: NOW,
        calendar_fn=lambda: (),
        gate_probe_fn=lambda: (False, None),
        tick_fn=lambda: (ENTRY, ENTRY),
        sleep=_no_sleep,
        method_fn=lambda: "forecaster_only",
        forecast_fn=_forecast,
    )
    report = await scheduler.run_cycle()
    assert "trade" not in events
    assert [record.reason for record in report.decisions] == [
        "superseded",
        "forecaster-failed",
    ]


async def test_forecaster_only_without_forecast_fn_is_a_skip() -> None:
    """No injected forecast_fn → a named skip, never a crash/trade."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        method_fn=lambda: "forecaster_only",
    )
    report = await scheduler.run_cycle()
    assert [record.reason for record in report.decisions] == [
        "superseded",
        "forecaster-unavailable",
    ]


async def test_forecaster_only_named_failure_is_fail_closed() -> None:
    """A ``success=False`` ForecastResult never trades (fail-closed)."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    failed = ForecastResult(
        success=False,
        model_id="timesfm-stub",
        timeframe="M15",
        symbol_gold=GOLD,
        symbol_dxy="USDX.",
        context_bars=32,
        horizon_bars=2,
        error_code="short-history",
    )

    async def _forecast(*args: Any, **kwargs: Any) -> ForecastResult:
        return failed

    scheduler = LiveScheduler(
        broker=broker,
        marker=InMemoryLoopMarker(),
        lifecycle=StubLifecycle(events),
        run_pipeline=_pipeline_stub(events, StubSummary()),  # type: ignore[arg-type]
        trade_fn=_trade_stub(events, _fill_outcome()),
        config=SchedulerConfig(stagger_s=0),
        detector=_detector_stub(events, _setup_result()),
        paused_fn=lambda: False,
        now_fn=lambda: NOW,
        calendar_fn=lambda: (),
        gate_probe_fn=lambda: (False, None),
        tick_fn=lambda: (ENTRY, ENTRY),
        sleep=_no_sleep,
        method_fn=lambda: "forecaster_only",
        forecast_fn=_forecast,
    )
    report = await scheduler.run_cycle()
    assert "trade" not in events
    assert [record.reason for record in report.decisions] == ["superseded", "forecaster-failed"]




def test_precheck_post_loss_cooldown_blocks_same_direction() -> None:
    from app.live.cooldown import LossCooldown

    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    cooldown = LossCooldown()
    cooldown.record_close("long", int(NOW.timestamp() * 1000) - 60_000, -1.0)
    scheduler, _, _ = _make(broker, events, cooldown=cooldown)

    blocked = scheduler._precheck(
        now=NOW, paused=False, windows=(), direction="long"
    )
    assert blocked is not None
    assert blocked[0] == "post-loss-cooldown"
    assert blocked[1] == "post-loss-cooldown"
    assert scheduler._precheck(
        now=NOW, paused=False, windows=(), direction="short"
    ) is None


def test_precheck_position_cap_blocks_at_cap_and_passes_below() -> None:
    """A global open-ticket cap: at/over the cap skips, below it proceeds."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        config=SchedulerConfig(stagger_s=0, max_open_positions=1),
    )
    now = NOW
    assert scheduler._precheck(now=now, paused=False, windows=(), active_tickets=[]) is None
    tripped = scheduler._precheck(now=now, paused=False, windows=(), active_tickets=["T-1"])
    assert tripped == ("position-cap", "position-cap", "1 open >= cap 1")
    # A configured cap of 2 admits one ticket but blocks two.
    scheduler._config = SchedulerConfig(stagger_s=0, max_open_positions=2)
    assert scheduler._precheck(now=now, paused=False, windows=(), active_tickets=["T-1"]) is None
    assert scheduler._precheck(
        now=now, paused=False, windows=(), active_tickets=["T-1", "T-2"]
    ) == ("position-cap", "position-cap", "2 open >= cap 2")


async def test_position_cap_skips_scan_before_pipeline() -> None:
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, marker, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=_trade_proposal_summary(),
        trade_outcome=_fill_outcome(),
        config=SchedulerConfig(stagger_s=0, max_open_positions=1),
    )
    report = await scheduler.run_cycle(active_tickets=["T-1"])
    assert "detector" in events  # detector-first: the pre-check follows it
    assert "pipeline" not in events  # cap blocks the spend
    assert "trade" not in events
    assert [record.reason for record in report.decisions] == [
        "superseded",
        "position-cap",
    ]
    cap_record = report.decisions[-1]
    assert cap_record.gate == "position-cap"
    assert "cap 1" in (cap_record.detail or "")
    assert scheduler.status().skip_counts["position-cap"] == 1
    assert marker.skip_count == 2  # superseded + position-cap


def test_precheck_tickets_unavailable_fails_cap_closed() -> None:
    """Review F2: an unreadable managed-ticket list must skip, not look empty."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, _ = _make(broker, events, config=SchedulerConfig(stagger_s=0))
    now = NOW
    # Unknown open set → fail closed even though ``active_tickets`` is empty.
    tripped = scheduler._precheck(
        now=now, paused=False, windows=(), active_tickets=[], tickets_unavailable=True
    )
    assert tripped is not None
    assert tripped[0] == "tickets-unavailable"
    assert tripped[1] == "position-cap"
    # A normal (readable) empty list still proceeds.
    assert (
        scheduler._precheck(
            now=now, paused=False, windows=(), active_tickets=[], tickets_unavailable=False
        )
        is None
    )


def test_detector_proposal_uses_live_risk_config_sl_tp_spine() -> None:
    """Review F4: detector_only SL/TP follow the operator RiskConfig, not defaults."""
    from app.db.models import DEFAULT_RISK_CONFIG

    params = StrategyParams()  # defaults 1.5 / 2.0
    overridden = DEFAULT_RISK_CONFIG.model_copy(update={"atrSlMultiplier": 3.0, "riskReward": 1.0})
    setup = _setup_result().setup
    assert setup is not None

    proposal = build_detector_proposal(
        symbol="XAUUSD-VIP",
        setup_id="M15@1",
        run_id="r1",
        setup=setup,
        params=params,
        risk_config=overridden,
    )
    assert proposal is not None
    expected_sl = setup.atr_at_trigger * 3.0
    assert abs(proposal.entry - proposal.sl) == pytest.approx(expected_sl)
    # TP = SL * riskReward(1.0), not SL * StrategyParams 2.0.
    assert abs(proposal.tp - proposal.entry) == pytest.approx(expected_sl)

    # No risk config → StrategyParams defaults (1.5) preserved.
    default_proposal = build_detector_proposal(
        symbol="XAUUSD-VIP",
        setup_id="M15@1",
        run_id="r1",
        setup=setup,
        params=params,
    )
    assert default_proposal is not None
    assert abs(default_proposal.entry - default_proposal.sl) == pytest.approx(
        setup.atr_at_trigger * 1.5
    )


async def test_duplicate_setup_skipped_before_pipeline() -> None:
    """A setup already traded (persisted marker) never re-runs the pipeline."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, marker, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=_trade_proposal_summary(),
        trade_outcome=_fill_outcome(),
    )
    # The latest M15 close is the scanned setup id; pre-mark it as traded.
    setup_id = f"M15@{(1_700_000_000 + _M15_STEP) * 1000}"
    marker.lastTradedSetupId = setup_id  # noqa: N815
    report = await scheduler.run_cycle()
    assert "pipeline" not in events  # deduped before any spend
    assert "trade" not in events
    assert [record.reason for record in report.decisions] == [
        "superseded",
        "setup-duplicate",
    ]
    dup = report.decisions[-1]
    assert dup.setup_id == setup_id
    assert dup.gate == "setup-dedup"
    assert scheduler.status().skip_counts["setup-duplicate"] == 1
    assert marker.skip_count == 2


async def test_detector_only_skips_pipeline_and_still_trades() -> None:
    """P2-1: ``detector_only`` never calls the LLM pipeline but still proposes.

    The detector setup is the entry; the proposal is built from it (ATR SL /
    RR TP) and flows through the injected trade fn with the method tagged.
    """
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    seen: list[OrderProposal] = []

    async def _trade(proposal: OrderProposal, current_price: float) -> OrderOutcome:
        events.append("trade")
        seen.append(proposal)
        return _fill_outcome()

    marker = InMemoryLoopMarker()
    lifecycle = StubLifecycle(events)
    scheduler = LiveScheduler(
        broker=broker,
        marker=marker,
        lifecycle=lifecycle,
        run_pipeline=_pipeline_stub(events, StubSummary()),  # type: ignore[arg-type]
        trade_fn=_trade,
        config=SchedulerConfig(stagger_s=0),
        detector=_detector_stub(events, _setup_result()),
        paused_fn=lambda: False,
        now_fn=lambda: NOW,
        calendar_fn=lambda: (),
        gate_probe_fn=lambda: (False, None),
        tick_fn=lambda: (ENTRY, ENTRY),
        sleep=_no_sleep,
        method_fn=lambda: "detector_only",
    )
    report = await scheduler.run_cycle()
    assert "pipeline" not in events  # no LLM spend for detector_only
    assert "trade" in events
    assert [record.reason for record in report.decisions] == ["superseded", "trade-filled"]
    (proposal,) = seen
    assert proposal.method == "detector_only"
    assert proposal.direction == "long"
    assert proposal.entry == ENTRY
    assert proposal.sl < proposal.entry < proposal.tp


async def test_multi_agent_still_calls_the_pipeline() -> None:
    """The legacy default routing is unchanged: the pipeline runs."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=_trade_proposal_summary(),
        trade_outcome=_fill_outcome(),
        method_fn=lambda: "multi_agent",
    )
    await scheduler.run_cycle()
    assert "pipeline" in events
    assert "trade" in events


async def test_default_method_is_detector_only_when_unwired() -> None:
    """No ``method_fn`` wired → the shipped detector_only default, no LLM spend."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=_trade_proposal_summary(),
        trade_outcome=_fill_outcome(),
        method_fn=None,
    )
    assert scheduler._method_fn() == "detector_only"
    await scheduler.run_cycle()
    assert "pipeline" not in events
    assert "trade" in events


async def test_duplicate_marker_honored_after_restart() -> None:
    """A marker persisted before a "restart" dedups the re-promoted setup.

    Simulates the RC-3 mechanism: a fresh ``LiveScheduler`` (cold ``BarTracker``)
    re-promotes the newest closed bar on its first poll; the persisted marker
    from the previous process must suppress the duplicate pipeline/order.
    """
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    # Process 1: fill a setup, which persists the marker.
    first, first_marker, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=_trade_proposal_summary(),
        trade_outcome=_fill_outcome(),
    )
    await first.run_cycle()
    assert "trade-filled" in [record.reason for record in first.records]
    assert first_marker.lastTradedSetupId is not None

    # Process 2: a brand-new scheduler (cold BarTracker) sees the same close.
    # The marker is the persistence seam: carry the stored id across the
    # "restart" exactly as the DB doc would.
    events.clear()
    second, second_marker, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=_trade_proposal_summary(),
        trade_outcome=_fill_outcome(),
    )
    second_marker.lastTradedSetupId = first_marker.lastTradedSetupId  # noqa: N815
    report = await second.run_cycle()
    assert "pipeline" not in events  # the pre-restart marker suppressed it
    assert [record.reason for record in report.decisions] == [
        "superseded",
        "setup-duplicate",
    ]


async def test_fill_records_setup_marker_but_rejection_does_not() -> None:
    """Only a real fill dedups the setup; rejected/failed stays viable."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, marker, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=_trade_proposal_summary(),
        trade_outcome=_fill_outcome(ticket=4242),
    )
    await scheduler.run_cycle()
    assert scheduler.records[-1].reason == "trade-filled"
    assert marker.lastTradedSetupId == f"M15@{(1_700_000_000 + _M15_STEP) * 1000}"  # noqa: N815
    assert marker.lastTradedAtMs == int(NOW.timestamp() * 1000)  # noqa: N815

    # A rejected outcome must not set the marker.
    events.clear()
    broker2 = RecordingBroker()
    _seed_rates(broker2)
    rejected, rejected_marker, _ = _make(
        broker2,
        events,
        detector_result=_setup_result(),
        pipeline_result=_trade_proposal_summary(),
        trade_outcome=_reject_outcome(),
    )
    await rejected.run_cycle()
    assert rejected.records[-1].reason == "order-rejected"
    assert rejected_marker.lastTradedSetupId is None  # noqa: N815
    assert rejected_marker.lastTradedAtMs == 0  # noqa: N815


async def test_dedup_read_failure_does_not_stall_the_loop() -> None:
    """A marker whose read raises degrades to "not a duplicate", never a crash."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    summary = StubSummary(outcome="pass", reason="why-pass")
    scheduler, marker, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),
        pipeline_result=summary,
    )

    async def _raising_get() -> object:
        raise RuntimeError("mongo down")

    marker.get = _raising_get  # type: ignore[method-assign]
    report = await scheduler.run_cycle()
    assert "pipeline" in events  # fail-open: the scan still spends
    assert [record.reason for record in report.decisions] == ["superseded", "pass"]


async def test_same_direction_long_refused_while_long_open() -> None:
    """Phase 0 0.1: a long candidate is skipped while a long position stays open."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, marker, _ = _make(
        broker,
        events,
        detector_result=_setup_result(),  # long setup
        pipeline_result=_trade_proposal_summary(),
        trade_outcome=_fill_outcome(),
        config=SchedulerConfig(stagger_s=0, max_open_positions=2),
    )
    report = await scheduler.run_cycle(active_tickets=[(1001, "long")])
    assert "pipeline" not in events  # same-direction blocks before the LLM spend
    assert "trade" not in events
    assert [record.reason for record in report.decisions] == [
        "superseded",
        "same-direction",
    ]
    record = report.decisions[-1]
    assert record.gate == "same-direction"
    assert "same-direction long" in (record.detail or "")
    assert scheduler.status().skip_counts["same-direction"] == 1
    assert marker.skip_count == 2  # superseded + same-direction


async def test_opposite_direction_short_allowed_while_long_open() -> None:
    """Phase 0 0.1: a short candidate passes the refusal while a long is open."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    base = _setup_result()
    assert base.setup is not None
    short_setup = DetectorResult(
        bias="short",
        setup=Setup(
            direction="short",
            bias="short",
            trigger_price=base.setup.trigger_price,
            atr_at_trigger=base.setup.atr_at_trigger,
            reasons=base.setup.reasons,
            touched_level=base.setup.touched_level,
        ),
        reasons=base.reasons,
        atr=base.atr,
    )
    scheduler, _, _ = _make(
        broker,
        events,
        detector_result=short_setup,
        pipeline_result=_trade_proposal_summary(),
        trade_outcome=_fill_outcome(),
        config=SchedulerConfig(stagger_s=0, max_open_positions=2),
    )
    report = await scheduler.run_cycle(active_tickets=[(1001, "long")])
    assert "pipeline" in events  # opposite direction passes the refusal
    assert "trade" in events
    reasons = [record.reason for record in report.decisions]
    assert "same-direction" not in reasons
    assert reasons[-1] == "trade-filled"


def test_precheck_same_direction_plain_tickets_skip_rule_only() -> None:
    """Direction-unknown (plain ``str``) tickets never trip the refusal."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, _ = _make(
        broker, events, config=SchedulerConfig(stagger_s=0, max_open_positions=2)
    )
    now = NOW
    # Same-direction tuple (ticket, "long") refuses a long candidate.
    tripped = scheduler._precheck(
        now=now,
        paused=False,
        windows=(),
        active_tickets=[(1001, "long")],
        direction="long",
    )
    assert tripped == (
        "same-direction",
        "same-direction",
        "1 open, same-direction long already open",
    )
    # Plain ticket strings carry no direction: the refusal must not fire.
    assert (
        scheduler._precheck(
            now=now, paused=False, windows=(), active_tickets=["T-1"], direction="long"
        )
        is None
    )
    # Opposite direction under the cap proceeds too.
    assert (
        scheduler._precheck(
            now=now,
            paused=False,
            windows=(),
            active_tickets=[(1001, "long")],
            direction="short",
        )
        is None
    )
    # With refuse_same_direction off, the identical tuple passes.
    scheduler._config = SchedulerConfig(
        stagger_s=0, max_open_positions=2, refuse_same_direction=False
    )
    assert (
        scheduler._precheck(
            now=now,
            paused=False,
            windows=(),
            active_tickets=[(1001, "long")],
            direction="long",
        )
        is None
    )


def test_precheck_direction_argument_preserves_cap_semantics() -> None:
    """The same-direction refusal sits ON TOP of the global cap, not over it."""
    events: list[str] = []
    broker = RecordingBroker()
    _seed_rates(broker)
    scheduler, _, _ = _make(
        broker, events, config=SchedulerConfig(stagger_s=0, max_open_positions=1)
    )
    now = NOW
    # Cap trips first for an opposite-direction candidate.
    tripped = scheduler._precheck(
        now=now,
        paused=False,
        windows=(),
        active_tickets=[(1001, "long")],
        direction="short",
    )
    assert tripped == ("position-cap", "position-cap", "1 open >= cap 1")
