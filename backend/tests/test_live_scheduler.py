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
from app.live.equity import EquityEngine
from app.live.lifecycle import CycleResult
from app.live.orders import GateSnapshot, OrderOutcome, OrderProposal
from app.live.parity import ParityResult
from app.live.scheduler import (
    InMemoryLoopMarker,
    LiveScheduler,
    SchedulerConfig,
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


class StubLifecycle:
    """Lifecycle double: logs calls, returns an empty pass."""

    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.calls = 0
        self.last_paused: bool | None = None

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
    on_parity_mismatch: Callable[[ParityResult], Awaitable[None]] | None = None,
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
        on_parity_mismatch=on_parity_mismatch,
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
        broker, events, detector_result=_setup_result(), pipeline_result=summary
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
