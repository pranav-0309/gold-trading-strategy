"""Dedup-corpus helper + fixed-holdout provenance shape (roadmap §0.3).

Two review fixes: (1) ``provenance.duplicate_of`` now has a consumer —
:func:`app.backtest.runner.deduplicated_corpus` excludes re-runs from the unique
count; (2) the holdout is a FIXED calendar window, reported as the run-window
intersection or explicitly unavailable when the run never reaches it, instead of
a fraction of each run's requested range. Pure helper tests plus one integration
run per holdout case against the shared throwaway test DB.
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.backtest.runner import (
    HOLDOUT_EXCLUDED_REASON,
    HOLDOUT_START_UTC,
    BacktestParams,
    BacktestRunner,
    _fixed_holdout_window,
    deduplicated_corpus,
)
from app.broker.base import Bar
from app.db.client import MongoDatabase
from app.db.repositories import OhlcRepository

GOLD = "XAUUSD-VIP"
SEP_START = int(datetime(2026, 9, 16, 12, 0, tzinfo=UTC).timestamp())  # inside fixed
MAR_START = int(datetime(2026, 3, 4, 12, 0, tzinfo=UTC).timestamp())  # before fixed


def _bar(t: int, o: float, h: float, lo: float, c: float) -> Bar:
    return Bar(time=t, open=o, high=h, low=lo, close=c, volume=1)


def _h4_long(end: int) -> list[Bar]:
    bars: list[Bar] = []
    prev = 1998.0
    for i in range(60):
        c = 2000.0 + i * 2.0
        bars.append(_bar(end - (59 - i) * 14400, prev, max(prev, c) + 1.5, min(prev, c) - 1.5, c))
        prev = c
    return bars


def _h1_span(end: int) -> list[Bar]:
    bars: list[Bar] = []
    prev = 1995.0
    for i in range(65):
        frac = abs(((i % 20) - 10) / 10)
        c = 1995.0 + 10.0 * frac
        bars.append(_bar(end - (64 - i) * 3600, prev, max(prev, c) + 1.0, min(prev, c) - 1.0, c))
        prev = c
    return bars


def _m15_with_trade(start: int) -> list[Bar]:
    """Alt book, one long trigger, then a rally (mirrors the runner fixtures)."""
    bars: list[Bar] = []
    prev = 2000.0
    for i in range(20):
        c = prev + (1.0 if i % 2 == 0 else -1.0)
        bars.append(_bar(start + i * 900, prev, max(prev, c) + 1.0, min(prev, c) - 1.0, c))
        prev = c
    trigger = _bar(start + 20 * 900, prev - 0.2, prev + 1.0, prev - 2.0, prev + 0.2)
    bars.append(trigger)
    prev = trigger.close
    for i in range(21, 33):
        bar = _bar(start + i * 900, prev, prev + 1.5, prev - 0.3, prev + 1.2)
        bars.append(bar)
        prev = bar.close
    return bars


def _params(date_from: str, date_to: str) -> BacktestParams:
    return BacktestParams(
        riskPct=1.0,
        kellyFraction=0.25,
        sessionWindows=["london", "newyork"],
        biasTimeframe="H4",
        entryTimeframe="M15",
        trailingStop=False,
        dateFrom=date_from,
        dateTo=date_to,
        atrPeriod=14,
    )


async def _seed_trio(test_db: MongoDatabase, m15: list[Bar]) -> None:
    repo = OhlcRepository(test_db)
    await repo.upsert_bars(GOLD, "M15", m15)
    await repo.upsert_bars(GOLD, "H1", _h1_span(m15[-1].time))
    await repo.upsert_bars(GOLD, "H4", _h4_long(m15[-1].time))


def test_fixed_holdout_window_intersects_or_excludes() -> None:
    sep_start = int(datetime(2026, 9, 1, tzinfo=UTC).timestamp())
    sep_end = int(datetime(2026, 9, 17, 23, 59, 59, tzinfo=UTC).timestamp())
    inside = _fixed_holdout_window(sep_start, sep_end)
    assert inside is not None
    # Fully inside the fixed window -> intersection is the run window itself.
    assert inside == (sep_start, sep_end)
    # A run that overlaps only the fixed window's head is clipped to the fixed start.
    head = _fixed_holdout_window(HOLDOUT_START_UTC - 86400, HOLDOUT_START_UTC + 86400)
    assert head == (HOLDOUT_START_UTC, HOLDOUT_START_UTC + 86400)
    # Entirely before the fixed window -> None (caller reports unavailable).
    assert _fixed_holdout_window(MAR_START, MAR_START + 86400) is None
    # Degenerate range -> None.
    assert _fixed_holdout_window(sep_end, sep_start) is None


def test_deduplicated_corpus_excludes_duplicate_configs() -> None:
    runs = [
        {"id": "a", "provenance": {"config_hash": "h1"}},
        {"id": "b", "provenance": {"config_hash": "h1", "duplicate_of": "a"}},
        {"id": "c", "provenance": {"config_hash": "h2"}},
        {"id": "d", "provenance": {"config_hash": "h1", "duplicate_of": "a"}},
    ]
    assert deduplicated_corpus(runs) == {"total": 4, "unique": 2, "duplicates": 2}
    assert deduplicated_corpus([]) == {"total": 0, "unique": 0, "duplicates": 0}
    # A bare provenance mapping works too (no wrapping "provenance" key).
    assert deduplicated_corpus([{"duplicate_of": "x"}]) == {
        "total": 1,
        "unique": 0,
        "duplicates": 1,
    }


async def test_provenance_carries_fixed_holdout_when_window_includes_it(
    test_db: MongoDatabase,
) -> None:
    m15 = _m15_with_trade(SEP_START)
    await _seed_trio(test_db, m15)
    runner = BacktestRunner(test_db)
    run_id = await runner.start(
        _params("2026-09-01", "2026-09-17"), risk_overrides={"maxPositionPct": 1000.0}
    )
    run = await runner.wait_for(run_id, timeout_s=120.0)
    assert run["status"] == "complete"
    holdout = run["provenance"]["holdout"]
    assert holdout["available"] is True and holdout["fixed"] is True
    # Intersection of the run window with the fixed window == the run window.
    assert holdout["holdoutStartMs"] == int(datetime(2026, 9, 1, tzinfo=UTC).timestamp()) * 1000
    assert holdout["holdoutEndMs"] == int(
        datetime(2026, 9, 17, 23, 59, 59, tzinfo=UTC).timestamp()
    ) * 1000
    assert "in_sample" in holdout and "out_of_sample" in holdout
    assert run["provenance"]["oos"]["n_paths"] == 1


async def test_provenance_reports_unavailable_when_window_excludes_holdout(
    test_db: MongoDatabase,
) -> None:
    m15 = _m15_with_trade(MAR_START)
    await _seed_trio(test_db, m15)
    runner = BacktestRunner(test_db)
    run_id = await runner.start(
        _params("2026-03-01", "2026-03-05"), risk_overrides={"maxPositionPct": 1000.0}
    )
    run = await runner.wait_for(run_id, timeout_s=120.0)
    assert run["status"] == "complete"
    holdout = run["provenance"]["holdout"]
    assert holdout["available"] is False and holdout["fixed"] is False
    assert holdout["reason"] == HOLDOUT_EXCLUDED_REASON
    # No fabricated fixed split: the fallback is explicitly labelled and only
    # the out-of-sample tail (never in_sample) is present.
    assert holdout["fallback"] is True
    assert "in_sample" not in holdout
    assert "boundary_ms" in holdout and "out_of_sample" in holdout
    assert "oos" in run["provenance"]


async def test_duplicate_rerun_is_flagged_and_excluded_from_corpus(
    test_db: MongoDatabase,
) -> None:
    m15 = _m15_with_trade(SEP_START)
    await _seed_trio(test_db, m15)
    runner = BacktestRunner(test_db)
    first = await runner.start(
        _params("2026-09-01", "2026-09-17"), risk_overrides={"maxPositionPct": 1000.0}
    )
    await runner.wait_for(first, timeout_s=120.0)
    second = await runner.start(
        _params("2026-09-01", "2026-09-17"), risk_overrides={"maxPositionPct": 1000.0}
    )
    await runner.wait_for(second, timeout_s=120.0)
    run1 = await runner.get(first)
    run2 = await runner.get(second)
    assert run1["provenance"].get("duplicate_of") is None
    assert run2["provenance"]["duplicate_of"] == first
    assert run1["provenance"]["config_hash"] == run2["provenance"]["config_hash"]
    assert deduplicated_corpus([run1, run2]) == {
        "total": 2,
        "unique": 1,
        "duplicates": 1,
    }
