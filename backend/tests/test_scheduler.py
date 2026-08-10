"""Tests for the scheduler build + guarded wrapper."""

from __future__ import annotations

import asyncio

import pytest

from mrg.jobs.scheduler import _guarded, build_scheduler


@pytest.mark.asyncio
async def test_guarded_skips_concurrent_runs() -> None:
    calls = 0

    async def slow() -> None:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)

    runner = _guarded("test_concurrent", slow)
    await asyncio.gather(runner(), runner(), runner())
    # First call enters the lock; the other two see it locked and skip.
    assert calls == 1


def test_build_scheduler_has_expected_jobs() -> None:
    sched = build_scheduler()
    job_ids = sorted(j.id for j in sched.get_jobs())
    # 6x ingest_candles + ingest_daily + eval_regime + ingest_events
    # + eval_signal + reconcile + live_poll + alert_poll = 13
    assert len(job_ids) == 13
    assert "ingest_daily" in job_ids
    assert "eval_regime" in job_ids
    assert "eval_signal" in job_ids
    assert "ingest_events" in job_ids
    assert "reconcile" in job_ids
    assert "live_poll" in job_ids
    assert "alert_poll" in job_ids
    assert any(j.startswith("ingest_4h_candles_") for j in job_ids)


def test_build_scheduler_uses_uae_timezone() -> None:
    from mrg.utils import UAE

    sched = build_scheduler()
    assert sched.timezone == UAE
