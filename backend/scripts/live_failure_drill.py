"""Phase 5 failure drills: MT5-disconnect / LLM-timeout / stale-calendar (plan §13.12).

Each drill runs the real :class:`app.live.scheduler.LiveScheduler` cycle
against fakes and asserts the §1 fail-safe verify: positions end
flat-or-managed and the loop is alive or cleanly halted, never half-open.

* ``mt5-disconnect``: every bar poll raises ``BrokerUnavailable``. Entries
  must halt after ``max_unavailable_cycles`` while the lifecycle pass keeps
  running (managed, never orphaned) and no order is ever sent.
* ``llm-timeout``: the pipeline raises ``TimeoutError`` on a flagged setup.
  The timeout must be RECORDED as a ``pipeline-timeout`` decision row (never
  propagated — the loop stays alive for the next cycle, no halt, no order,
  positions flat).
* ``stale-calendar``: a blocked window covers now (the news-spike stand-in).
  The detector runs first (plan order: detector → pre-check), then the
  scheduler records a ``calendar-blocked`` skip — zero pipeline calls
  (zero LLM spend), zero orders.

Run from ``backend/``::

    uv run python scripts/live_failure_drill.py [--drills mt5-disconnect,llm-timeout]

Safe mode only: ``FakeBroker`` + in-memory marker, no Mongo, no MT5, no
keys. The script refuses live-broker configurations outright.
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import asyncio
import os
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.broker.base import Bar, BrokerUnavailable
from app.broker.fake import FakeBroker
from app.live.lifecycle import CycleResult
from app.live.scheduler import InMemoryLoopMarker, LiveScheduler, SchedulerConfig
from app.risk.session import BlockedWindow
from app.strategy.detector import DetectorResult, Setup

GOLD = "XAUUSD-VIP"
ENTRY = 2650.0
NOW = datetime(2026, 9, 16, 12, 0, tzinfo=UTC)  # Wednesday noon UTC: session open
M15_STEP = 900

DRILLS: tuple[str, ...] = ("mt5-disconnect", "llm-timeout", "stale-calendar")


def _assert_no_live_broker() -> None:
    """Refuse live-broker configurations (drills run on fakes only)."""
    from app.settings import get_settings

    settings = get_settings()
    server = f"{settings.mt5_server or ''} {os.environ.get('MT5_SERVER', '')}".lower()
    if "demo" not in server and any(k in server for k in ("real", "live", "prod")):
        raise SystemExit(
            f"Refusing: configured server {server.strip()!r} looks like a live account."
        )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--drills",
        default=",".join(DRILLS),
        help=f"Comma-separated subset of {','.join(DRILLS)} (default: all).",
    )
    return parser.parse_args()


def _bar(time: int, *, close: float = ENTRY) -> Bar:
    return Bar(
        time=time, open=close - 1.0, high=close + 1.0, low=close - 2.0, close=close, volume=10
    )


def _series(start: int, step: int, count: int) -> list[Bar]:
    return [_bar(start + index * step, close=ENTRY + index) for index in range(count)]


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


class CountingLifecycle:
    """Lifecycle double: counts passes, manages nothing (positions stay flat)."""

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


def _scheduler(
    broker: FakeBroker,
    lifecycle: CountingLifecycle,
    *,
    run_pipeline: Any,
    detector: Any = None,
    calendar: Any = None,
    trade_fn: Any = None,
) -> LiveScheduler:
    async def _never_trade(proposal: Any, price: float) -> Any:
        raise AssertionError("drills never reach the trade function")

    return LiveScheduler(
        broker=broker,
        marker=InMemoryLoopMarker(),
        lifecycle=lifecycle,
        run_pipeline=run_pipeline,
        trade_fn=trade_fn if trade_fn is not None else _never_trade,
        config=SchedulerConfig(stagger_s=0.0, max_unavailable_cycles=3, symbol=GOLD),
        detector=detector if detector is not None else (lambda *a, **k: _setup_result()),
        now_fn=lambda: NOW,
        calendar_fn=calendar if calendar is not None else (lambda: ()),
    )


async def _drill_disconnect() -> bool:
    """MT5 down: entries halt after N cycles, lifecycle keeps managing, no orders."""
    broker = FakeBroker()
    broker.fail_with["rates_from_pos"] = BrokerUnavailable("terminal IPC down (drill)")
    lifecycle = CountingLifecycle()
    calls: list[str] = []

    async def _pipeline_must_not_run(*args: Any, **kwargs: Any) -> Any:
        calls.append("pipeline")
        raise AssertionError("no setup scan is possible while polls fail")

    scheduler = _scheduler(broker, lifecycle, run_pipeline=_pipeline_must_not_run)
    for _ in range(5):
        await scheduler.run_cycle()
    flat = broker.open_positions == [] and broker.orders_sent == []
    halted = scheduler.entry_halt and scheduler.halt_reason == "broker-unavailable"
    managed = lifecycle.calls == 5
    ok = flat and halted and managed and calls == []
    print(
        f"[{'PASS' if ok else 'FAIL'}] mt5-disconnect: halted={halted} "
        f"lifecycle_passes={lifecycle.calls}/5 orders={len(broker.orders_sent)} flat={flat}"
    )
    return ok


async def _drill_llm_timeout() -> bool:
    """LLM timeout: recorded as a pipeline-timeout row, loop alive, positions flat.

    A propagating ``TimeoutError`` fails the drill: the scheduler must record
    the fault and continue (no ``try/except`` here by design — propagation
    crashes this drill).
    """
    broker = FakeBroker()
    t0 = 1_700_000_000
    broker.rates["M5"] = _series(t0, 300, 3)
    broker.rates["M15"] = _series(t0, M15_STEP, 3)
    broker.rates["H1"] = _series(t0, 3600, 3)
    broker.rates["H4"] = _series(t0, 14400, 3)
    lifecycle = CountingLifecycle()

    async def _timeout(*args: Any, **kwargs: Any) -> Any:
        raise TimeoutError("LLM request timed out (drill)")

    scheduler = _scheduler(broker, lifecycle, run_pipeline=_timeout)
    for cycle in range(2):
        if cycle == 1:
            # Advance one M15 close so the second cycle scans (and times out) again.
            broker.rates["M15"].append(_bar(t0 + 3 * M15_STEP, close=ENTRY + 3))
        await scheduler.run_cycle()
    timeouts = sum(1 for record in scheduler.records if record.reason == "pipeline-timeout")
    alive = scheduler.cycle == 2 and not scheduler.entry_halt
    flat = broker.open_positions == [] and broker.orders_sent == []
    managed = lifecycle.calls == 2
    ok = timeouts == 2 and alive and flat and managed
    print(
        f"[{'PASS' if ok else 'FAIL'}] llm-timeout: recorded={timeouts}/2 alive={alive} "
        f"lifecycle_passes={lifecycle.calls}/2 orders={len(broker.orders_sent)} flat={flat}"
    )
    return ok


async def _drill_stale_calendar() -> bool:
    """Stale calendar: detector runs first, then calendar-blocked skip, zero spend, zero orders."""
    broker = FakeBroker()
    t0 = 1_700_000_000
    broker.rates["M5"] = _series(t0, 300, 3)
    broker.rates["M15"] = _series(t0, M15_STEP, 3)
    broker.rates["H1"] = _series(t0, 3600, 3)
    broker.rates["H4"] = _series(t0, 14400, 3)
    lifecycle = CountingLifecycle()
    pipeline_calls: list[str] = []
    detector_calls: list[str] = []

    async def _pipeline(*args: Any, **kwargs: Any) -> Any:
        pipeline_calls.append("pipeline")
        raise AssertionError("calendar-blocked skips must precede the pipeline")

    def _detector(*args: Any, **kwargs: Any) -> DetectorResult:
        detector_calls.append("detector")
        return _setup_result()

    window = BlockedWindow(
        start=NOW - timedelta(hours=1), end=NOW + timedelta(hours=1), reason="stale-calendar-drill"
    )
    scheduler = _scheduler(
        broker, lifecycle, run_pipeline=_pipeline, detector=_detector, calendar=lambda: (window,)
    )
    report = await scheduler.run_cycle()
    reasons = [record.reason for record in report.decisions]
    blocked = "calendar-blocked" in reasons
    detected_first = detector_calls != []
    ok = blocked and detected_first and pipeline_calls == [] and broker.orders_sent == []
    print(
        f"[{'PASS' if ok else 'FAIL'}] stale-calendar: decisions={reasons} "
        f"pipeline_calls={len(pipeline_calls)} detector_calls={len(detector_calls)} "
        f"orders={len(broker.orders_sent)}"
    )
    return ok


async def _main() -> int:
    args = _parse_args()
    _assert_no_live_broker()
    wanted = [part.strip() for part in args.drills.split(",") if part.strip()]
    unknown = [name for name in wanted if name not in DRILLS]
    if unknown:
        raise SystemExit(f"Unknown drills: {unknown}; choose from {','.join(DRILLS)}.")
    results: dict[str, bool] = {}
    if "mt5-disconnect" in wanted:
        results["mt5-disconnect"] = await _drill_disconnect()
    if "llm-timeout" in wanted:
        results["llm-timeout"] = await _drill_llm_timeout()
    if "stale-calendar" in wanted:
        results["stale-calendar"] = await _drill_stale_calendar()
    failed = [name for name, ok in results.items() if not ok]
    print(
        f"drills={len(results)} passed={len(results) - len(failed)} "
        f"failed={failed or 'none'} MT5 writes=0"
    )
    if failed:
        print("FAILURE-DRILL FAIL: at least one drill did not fail safe")
        return 1
    print("FAILURE-DRILL PASS: every drill failed safe (flat-or-managed, alive-or-halted)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
