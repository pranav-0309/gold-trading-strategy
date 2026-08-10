"""APScheduler wiring for the four Phase 0 jobs.

Schedule (per docs/ARCHITECTURE.md §7 and docs/STRATEGY.md §4):
- ingest_4h_candles: 04:05, 08:05, 12:05, 16:05, 20:05, 00:05 UAE
- ingest_daily:     01:00 UAE
- ingest_events:    01:30 UAE
- eval_regime:      01:15 UAE (15 min after ingest_daily)
- eval_signal:      00:10, 04:10, 08:10, 12:10, 16:10, 20:10 UAE (Phase 2)

Uses AsyncIOScheduler so jobs can `await` OANDA / FMP / FRED calls directly.
A per-job lock prevents re-entrancy (a slow run is skipped if the previous
one is still in flight).
"""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from mrg.utils import UAE
from mrg.utils.logging import get_logger

log = get_logger("mrg.jobs.scheduler")

_locks: dict[str, asyncio.Lock] = {}


def _guarded(name: str, fn: Callable[[], Awaitable[None]]) -> Callable[[], Awaitable[None]]:
    async def _wrapped() -> None:
        lock = _locks.setdefault(name, asyncio.Lock())
        if lock.locked():
            log.warning("job_skipped_still_running", job=name)
            return
        async with lock:
            try:
                await fn()
            except Exception as exc:  # belt-and-suspenders; jobs already log
                log.error("job_uncaught", job=name, error=str(exc))

    return _wrapped


def build_scheduler() -> AsyncIOScheduler:
    sched = AsyncIOScheduler(timezone=UAE)

    # 4H candle ingestion at 04:05, 08:05, 12:05, 16:05, 20:05, 00:05 UAE.
    for hour, minute in [(0, 5), (4, 5), (8, 5), (12, 5), (16, 5), (20, 5)]:
        sched.add_job(
            _guarded("ingest_4h_candles", _run_ingest_candles),
            CronTrigger(hour=hour, minute=minute, timezone=UAE),
            id=f"ingest_4h_candles_{hour:02d}{minute:02d}",
            replace_existing=True,
            max_instances=1,
        )

    sched.add_job(
        _guarded("ingest_daily", _run_ingest_daily),
        CronTrigger(hour=1, minute=0, timezone=UAE),
        id="ingest_daily",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        _guarded("eval_regime", _run_eval_regime),
        CronTrigger(hour=1, minute=15, timezone=UAE),
        id="eval_regime",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        _guarded("ingest_events", _run_ingest_events),
        CronTrigger(hour=1, minute=30, timezone=UAE),
        id="ingest_events",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        _guarded("eval_signal", _run_eval_signal),
        CronTrigger(hour="0,4,8,12,16,20", minute=10, timezone=UAE),
        id="eval_signal",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        _guarded("reconcile", _run_reconcile),
        IntervalTrigger(minutes=5, timezone=UAE),
        id="reconcile",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        _guarded("live_poll", _run_live_poll),
        IntervalTrigger(seconds=60, timezone=UAE),
        id="live_poll",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        _guarded("alert_poll", _run_alert_poll),
        IntervalTrigger(seconds=60, timezone=UAE),
        id="alert_poll",
        replace_existing=True,
        max_instances=1,
    )

    return sched


async def _run_ingest_candles() -> None:
    from mrg.jobs import ingest_candles

    await ingest_candles.run()


async def _run_ingest_daily() -> None:
    from mrg.jobs.ingest_daily import run

    await run()


async def _run_ingest_events() -> None:
    from mrg.jobs.ingest_events import run

    await run()


async def _run_eval_regime() -> None:
    from mrg.jobs.eval_regime import run

    # The job is synchronous internally (regime state machine is in-process)
    run()


async def _run_eval_signal() -> None:
    from mrg.jobs.eval_signal import run_eval_signal

    run_eval_signal(bus=None)


async def _run_reconcile() -> None:
    from mrg.jobs.reconcile import run_reconcile
    run_reconcile()


async def _run_live_poll() -> None:
    from mrg.jobs.live_poll import run_live_poll
    run_live_poll()


async def _run_alert_poll() -> None:
    from mrg import db as db_module
    from mrg.jobs import alert_poll

    db = db_module.SessionLocal()
    try:
        await alert_poll.run_alert_poll(db)
    finally:
        db.close()


def replay_on_startup() -> int:
    """Replay any candles missed since the last eval (bounded to 24h)."""
    from mrg.db import SessionLocal
    from mrg.paper.replay import replay_missed_candles

    db = SessionLocal()
    try:
        return replay_missed_candles(db)
    finally:
        db.close()


# Eager-mode runners used by tests and one-shot triggers.
async def trigger_ingest_candles() -> None:
    await _run_ingest_candles()


async def trigger_ingest_daily() -> None:
    await _run_ingest_daily()


async def trigger_ingest_events() -> None:
    await _run_ingest_events()


def trigger_eval_regime() -> None:
    _run_eval_regime()


async def trigger_eval_signal() -> None:
    await _run_eval_signal()
