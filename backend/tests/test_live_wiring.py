"""Live-loop production wiring seams over ``app.main`` helpers (review §1.1–§1.6).

Covers the seams ``_wire_live_loop`` threads together, through the
module-level helpers (the supervised wrapper itself needs a live broker/DB,
so it stays out of unit tests):

* operator ``RiskConfig`` flows into ``GateSnapshot`` (``config`` never None)
  plus the scheduler/lifecycle derivations (§1.1);
* the per-cycle controller status refresh path (§1.6);
* the watchdog observe mapping reacting to a broker-unavailable streak,
  including auto-resume on recovery (§1.4);
* the parity-mismatch callback recording + controller mirror (§1.2);
* the gate-probe cache tripping only on account-level gates (§1.5).

Fakes only: ``FakeBroker``, in-memory marker/store, no MT5/network/keys.
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from app.api.routes_loop import LoopController
from app.broker.base import Bar
from app.broker.fake import FakeBroker, make_spec
from app.broker.symbols import SymbolMap, SymbolRegistry
from app.db.models import RiskConfig
from app.live.equity import EquityEngine
from app.live.lifecycle import CycleResult
from app.live.orders import OrderOutcome, OrderProposal
from app.live.parity import ParityResult
from app.live.scheduler import DecisionRecord, InMemoryLoopMarker, LiveScheduler, SchedulerConfig
from app.live.watchdog import Watchdog, WatchdogConfig
from app.main import (
    GateProbeCache,
    build_trade_gates,
    gate_from_decisions,
    lifecycle_config_from_risk,
    observe_loop_watchdog,
    record_parity_mismatch,
    refresh_loop_status,
    resolve_strategy_params,
    scheduler_cutoffs_from_risk,
)
from app.risk.engine import resolve_drawdown_state
from app.strategy.detector import DetectorResult
from app.strategy.params import StrategyParams

GOLD = "XAUUSD-VIP"
ENTRY = 2650.0
NOW = datetime(2026, 9, 16, 12, 0, tzinfo=UTC)  # Wednesday noon UTC: session open
T0 = 1_700_000_000


def _risk(**overrides: object) -> RiskConfig:
    """Operator-style risk config with sane required fields."""
    base: dict[str, object] = {
        "riskPerTradePct": 2.5,
        "dailyLossCapPct": 4.0,
        "drawdownGatePct": 5.0,
        "coolingOffHours": 24,
        "openRiskCapPct": 3.0,
        "kellyFraction": 0.25,
        "trailingStopEnabled": True,
        "atrPeriod": 14,
        "maxPositionPct": 3.0,
    }
    base.update(overrides)
    return RiskConfig.model_validate(base)


def _bar(time: int, *, close: float = ENTRY) -> Bar:
    return Bar(
        time=time, open=close - 1.0, high=close + 1.0, low=close - 2.0, close=close, volume=10
    )


def _no_setup() -> DetectorResult:
    return DetectorResult(bias="long", setup=None, reasons=("no-setup",), atr=2.0)


class _LifecycleStub:
    """Lifecycle double: manages nothing, counts passes."""

    def __init__(self) -> None:
        self.calls = 0

    async def run_cycle(
        self,
        *,
        prices: Mapping[str, tuple[float, float]],
        now_ms: int,
        now_utc: datetime,
        paused: bool = False,
    ) -> CycleResult:
        self.calls += 1
        return CycleResult()


class _CountingMarker:
    """Marker double counting parity-mismatch records."""

    def __init__(self) -> None:
        self.parity_records = 0

    async def record_parity_mismatch(self, count: int = 1) -> object:
        self.parity_records += count
        return None


class _TicketStore:
    """Store double with a scripted open-ticket count."""

    def __init__(self, open_tickets: int = 0) -> None:
        self.open_tickets = open_tickets

    async def count_open(self) -> int:
        return self.open_tickets


async def _never_trade(proposal: OrderProposal, price: float) -> OrderOutcome:
    raise AssertionError("wiring tests never reach the trade function")


async def _never_run(*args: object, **kwargs: object) -> object:
    raise AssertionError("wiring tests never reach the pipeline")


def _registry() -> SymbolRegistry:
    registry = SymbolRegistry(SymbolMap(gold=GOLD, dxy="USDX."))
    registry.set_spec(make_spec(GOLD))
    return registry


def test_risk_config_flows_into_gate_snapshot() -> None:
    """The operator config reaches the order path: ``GateSnapshot.config`` is it."""
    risk = _risk()
    spec = make_spec(GOLD)
    gates = build_trade_gates(
        equity=100_000.0,
        gold_spec=spec,
        now=NOW,
        risk=risk,
        registry=_registry(),
    )
    assert gates.config is risk
    assert gates.config is not None
    assert gates.equity == 100_000.0
    assert gates.specs is not None and gates.specs[GOLD] == spec


def test_risk_config_derives_scheduler_and_lifecycle() -> None:
    """Weekend/trailing/session values are read from RiskConfig, never re-declared."""
    risk = _risk(
        weekendFlatTimeGMT="21:45 Friday",
        fridayEntryCutoffGMT="21:30",
        sundayReopenGMT="22:05",
        atrTrailMultiplier=2.5,
        breakEvenBufferPoints=12.0,
    )
    friday, sunday = scheduler_cutoffs_from_risk(risk)
    assert (friday, sunday) == ("21:30", "22:05")
    lifecycle_cfg = lifecycle_config_from_risk(risk)
    assert lifecycle_cfg.trailing_enabled is True
    assert lifecycle_cfg.atr_trail_multiplier == 2.5
    assert lifecycle_cfg.break_even_buffer_points == 12.0
    assert lifecycle_cfg.weekend_flat_time == "21:45"
    assert resolve_strategy_params() == StrategyParams()


def test_live_lifecycle_gets_the_stored_bar_reader() -> None:
    """P0-2: the live lifecycle must receive the stored M15 reader, not wall clock."""
    import inspect

    from app import main

    source = inspect.getsource(main._wire_live_loop)
    assert "bars_fn=_lifecycle_bars" in source


def test_lifecycle_config_reads_time_stop_from_strategy_params() -> None:
    """Roadmap 3.3 time stop is sourced from StrategyParams (one source of truth)."""
    risk = _risk()
    assert lifecycle_config_from_risk(risk, StrategyParams(time_stop_bars=7)).time_stop_bars == 7
    # No explicit params -> the shipped ts16 default; the conditional knobs are off.
    default = lifecycle_config_from_risk(risk)
    assert default.time_stop_bars == 16
    assert default.time_stop_hold_min_r is None
    assert default.time_stop_extended_bars is None


def test_gate_from_decisions_picks_first_tripped_gate() -> None:
    """Gate-veto / veto / gates-tripped rows feed the watchdog latch input."""
    assert gate_from_decisions(()) is None
    veto = DecisionRecord(
        cycle=1, timestamp_ms=1, setup_id="s", reason="gate-veto", gate="daily_loss"
    )
    skipped = DecisionRecord(cycle=1, timestamp_ms=1, setup_id="s", reason="pass")
    assert gate_from_decisions((skipped, veto)) == "daily_loss"


async def test_status_seams_update_path() -> None:
    """One status refresh mirrors scheduler/store/engine state onto the controller."""
    broker = FakeBroker()
    scheduler = LiveScheduler(
        broker=broker,
        marker=InMemoryLoopMarker(),
        lifecycle=_LifecycleStub(),
        run_pipeline=_never_run,
        trade_fn=_never_trade,
        config=SchedulerConfig(stagger_s=0.0, symbol=GOLD),
        detector=lambda *args, **kwargs: _no_setup(),
        now_fn=lambda: NOW,
        tick_fn=lambda: (ENTRY, ENTRY + 0.2),
        equity=EquityEngine(_registry()),
    )
    controller = LoopController(scheduler)
    now_ms = T0 * 1000

    fold_ms, folds = await refresh_loop_status(
        controller=controller,
        scheduler=scheduler,
        store=_TicketStore(open_tickets=2),
        engine=None,
        now_ms=now_ms,
        last_fold_ms=None,
        last_folds=0,
    )
    assert controller.open_tickets == 2
    assert controller.parity_mismatch_count == 0
    assert controller.pipeline_busy is False
    assert controller.equity_snapshot_age_ms is None
    assert (fold_ms, folds) == (None, 0)

    await scheduler.run_cycle()
    fold_ms, folds = await refresh_loop_status(
        controller=controller,
        scheduler=scheduler,
        store=_TicketStore(open_tickets=0),
        engine=None,
        now_ms=now_ms + 5_000,
        last_fold_ms=fold_ms,
        last_folds=folds,
    )
    assert (fold_ms, folds) == (now_ms + 5_000, 1)
    assert controller.equity_snapshot_age_ms == 0
    assert controller.open_tickets == 0


async def test_watchdog_wiring_reacts_to_broker_unavailable_streak() -> None:
    """Three unavailable cycles halt entries via the observe mapping; recovery resumes."""
    from app.broker.base import BrokerUnavailable

    broker = FakeBroker()
    broker.fail_with["rates_from_pos"] = BrokerUnavailable("terminal IPC down")
    scheduler = LiveScheduler(
        broker=broker,
        marker=InMemoryLoopMarker(),
        lifecycle=_LifecycleStub(),
        run_pipeline=_never_run,
        trade_fn=_never_trade,
        config=SchedulerConfig(stagger_s=0.0, max_unavailable_cycles=3, symbol=GOLD),
        detector=lambda *args, **kwargs: _no_setup(),
        now_fn=lambda: NOW,
    )
    watchdog = Watchdog(
        config=WatchdogConfig(stall_ms=30_000, broker_halt_cycles=3, parity_halt_count=3)
    )
    # Mirror production: the supervisor observes once per cycle, so the
    # watchdog's own streak builds over cycles (a single observe with
    # broker_unavailable=True is only streak 1 of 3).
    last_parity = 0
    halted = None
    for _ in range(3):
        await scheduler.run_cycle()
        heartbeat_ms = scheduler.status().last_heartbeat_ms
        halted, last_parity = observe_loop_watchdog(
            watchdog=watchdog,
            scheduler=scheduler,
            engine=None,
            decisions=(),
            paused=False,
            now_ms=heartbeat_ms + 1_000,
            last_parity_count=last_parity,
        )
    assert halted is not None
    assert halted.entries_halted is True
    assert halted.halt_reason == "broker-unavailable"

    broker.fail_with.pop("rates_from_pos", None)
    await scheduler.run_cycle()
    assert scheduler.unavailable_streak == 0
    resumed, _ = observe_loop_watchdog(
        watchdog=watchdog,
        scheduler=scheduler,
        engine=None,
        decisions=(),
        paused=False,
        now_ms=scheduler.status().last_heartbeat_ms + 1_000,
        last_parity_count=0,
    )
    assert resumed.auto_resumed is True
    assert resumed.recovery_lite_due is True


async def test_parity_callback_records_and_mirrors() -> None:
    """A stored-vs-polled divergence records the marker and mirrors the controller."""
    broker = FakeBroker()
    broker.rates["M15"] = [_bar(T0 + index * 900, close=ENTRY + index) for index in range(3)]
    stored = [_bar(T0 + index * 900, close=ENTRY + 100 + index) for index in range(2)]
    marker = _CountingMarker()
    scheduler = LiveScheduler(
        broker=broker,
        marker=InMemoryLoopMarker(),
        lifecycle=_LifecycleStub(),
        run_pipeline=_never_run,
        trade_fn=_never_trade,
        config=SchedulerConfig(stagger_s=0.0, symbol=GOLD),
        detector=lambda *args, **kwargs: _no_setup(),
        now_fn=lambda: NOW,
        stored_bars_fn=lambda timeframe: tuple(stored) if timeframe == "M15" else (),
    )
    controller = LoopController(scheduler)

    async def _on_mismatch(result: ParityResult) -> None:
        await record_parity_mismatch(
            marker=marker, controller=controller, scheduler=scheduler, result=result
        )

    object.__setattr__(scheduler, "_on_parity_mismatch", _on_mismatch)
    report = await scheduler.run_cycle()
    assert scheduler.status().parity_mismatch_count == 1
    assert marker.parity_records == 1
    assert controller.parity_mismatch_count == 1
    assert any("parity" in note for note in report.poll_notes)


def test_gate_probe_trips_only_on_account_gates() -> None:
    """Drawdown trips the probe; a healthy snapshot does not; empty raises (fail-closed)."""
    cache = GateProbeCache()
    try:
        cache.probe()
    except RuntimeError:
        pass
    else:
        raise AssertionError("empty probe cache must raise (fail-closed)")

    spec = make_spec(GOLD)
    # Isolate drawdown: day_baseline == equity so the daily-loss gate (checked
    # first by the engine) holds, while peak 100k -> equity 90k is a 10%
    # drawdown against the 5% gate.
    tripped = build_trade_gates(
        equity=90_000.0,
        gold_spec=spec,
        now=NOW,
        risk=_risk(drawdownGatePct=5.0),
        peak_equity=100_000.0,
        day_baseline=90_000.0,
    )
    cache.update(tripped)
    assert cache.probe() == (True, "drawdown")

    healthy = build_trade_gates(
        equity=100_000.0,
        gold_spec=spec,
        now=NOW,
        risk=_risk(),
        peak_equity=100_000.0,
        day_baseline=100_000.0,
    )
    cache.update(healthy)
    assert cache.probe() == (False, None)


def test_gate_probe_snapshot_freezes_live_risk_inputs() -> None:
    """The runner's freeze inputs come from the last-good snapshot (equity + gold spec)."""
    cache = GateProbeCache()
    try:
        _ = cache.snapshot
    except RuntimeError:
        pass
    else:
        raise AssertionError("empty probe cache must raise (fail-closed)")

    spec = make_spec(GOLD)
    cache.update(
        build_trade_gates(
            equity=123_456.0,
            gold_spec=spec,
            now=NOW,
            risk=_risk(),
            peak_equity=123_456.0,
            day_baseline=123_456.0,
        )
    )
    frozen = cache.snapshot
    assert frozen.equity == 123_456.0
    assert frozen.spec == spec


def test_expired_cooldown_probe_does_not_retrip_on_stale_peak() -> None:
    """The live probe/gate seam must resolve the drawdown state before gating.

    Regression for the live-vs-backtest divergence: after a cooldown expires the
    frozen peak is stale. Unresolved, ``build_trade_gates`` would read
    ``peak=100k`` vs ``equity=90k`` and emit a numeric fresh-trip veto (re-arming
    forever). Resolving first (as ``observe_equity`` does) resets the peak to the
    current equity, so the probe holds.
    """
    spec = make_spec(GOLD)
    risk = _risk(drawdownGatePct=5.0)
    expired = NOW - timedelta(hours=1)
    peak, cooldown = resolve_drawdown_state(
        NOW, 90_000.0, 100_000.0, expired
    )
    assert (peak, cooldown) == (90_000.0, None)
    gate = build_trade_gates(
        equity=90_000.0,
        gold_spec=spec,
        now=NOW,
        risk=risk,
        peak_equity=peak,
        day_baseline=90_000.0,
        drawdown_cooldown_until=cooldown,
    )
    cache = GateProbeCache()
    cache.update(gate)
    assert cache.probe() == (False, None)
