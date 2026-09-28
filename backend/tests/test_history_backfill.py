"""Tests for the gap-aware history backfill service (no Mongo, no real MT5).

The broker is a thin async adapter over ``tests.fake_mt5.FakeMt5`` (the same
scriptable terminal fake the worker tests use): seed ``fake.rates`` with
``make_rate_arrays`` and the adapter serves ``rates_in_range`` from
``copy_rates_range``. The cache is an in-memory ``OhlcRepository`` stub keyed
by ``(symbol, timeframe, time)`` with idempotent upserts.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime

import pytest

from app.backtest.warmup import required_fetch_start
from app.broker.base import Bar, BrokerUnavailable
from app.market.history_backfill import BackfillReport, HistoryBackfillService
from app.timeframes import TIMEFRAME_SECONDS, Timeframe
from tests.fake_mt5 import TIMEFRAME_H1, TIMEFRAME_H4, TIMEFRAME_M15, FakeMt5, make_rate_arrays

SYMBOL = "XAUUSD"

_TF_TO_MT5: dict[Timeframe, int] = {
    "M15": TIMEFRAME_M15,
    "H1": TIMEFRAME_H1,
    "H4": TIMEFRAME_H4,
}


def _grid(fetch_start: int, end_s: int, tf: Timeframe) -> list[int]:
    """Consecutive grid-aligned bar times covering ``[fetch_start, end_s]``."""
    step = TIMEFRAME_SECONDS[tf]
    times: list[int] = []
    tick = fetch_start
    while tick <= end_s:
        times.append(tick)
        tick += step
    return times


def _bars(times: list[int], base: float = 2000.0) -> list[Bar]:
    return [
        Bar(time=tick, open=base, high=base + 1.0, low=base - 1.0, close=base + 0.5, volume=10)
        for tick in times
    ]


def _seed_fake(fake: FakeMt5, tf: Timeframe, times: list[int]) -> None:
    """Store grid bars in the terminal fake so ``copy_rates_range`` serves them."""
    fake.rates[_TF_TO_MT5[tf]] = make_rate_arrays(
        [(tick, 2000.0, 2001.0, 1999.0, 2000.5, 10) for tick in times]
    )


def _rate_arrays_to_bars(fake: FakeMt5, tf: Timeframe, m_from: int, m_to: int) -> list[Bar]:
    arrays = fake.copy_rates_range(
        SYMBOL,
        _TF_TO_MT5[tf],
        datetime.fromtimestamp(m_from, tz=UTC),
        datetime.fromtimestamp(m_to, tz=UTC),
    )
    if arrays is None:
        return []
    count = len(arrays)
    times = arrays["time"]
    opens = arrays["open"]
    highs = arrays["high"]
    lows = arrays["low"]
    closes = arrays["close"]
    volumes = arrays["tick_volume"]
    return [
        Bar(
            time=int(times[i]),
            open=float(opens[i]),
            high=float(highs[i]),
            low=float(lows[i]),
            close=float(closes[i]),
            volume=int(volumes[i]),
        )
        for i in range(count)
    ]


class FakeRangeBroker:
    """Async ``rates_in_range`` adapter over ``FakeMt5`` with a call log."""

    def __init__(self, fake: FakeMt5, fail_on: set[Timeframe] | None = None) -> None:
        self._fake = fake
        self.fail_on = fail_on or set()
        self.calls: list[tuple[Timeframe, int, int, str | None]] = []

    async def rates_in_range(
        self,
        timeframe: Timeframe,
        utc_from_s: int,
        utc_to_s: int,
        symbol: str | None = None,
    ) -> list[Bar]:
        self.calls.append((timeframe, utc_from_s, utc_to_s, symbol))
        if timeframe in self.fail_on:
            raise BrokerUnavailable(f"scripted failure for {timeframe}")
        return _rate_arrays_to_bars(self._fake, timeframe, utc_from_s, utc_to_s)


class FakeOhlcRepository:
    """In-memory ``(symbol, timeframe, time)`` bar store with idempotent upserts."""

    def __init__(self) -> None:
        self._bars: dict[tuple[str, Timeframe], dict[int, Bar]] = {}

    async def get_times(
        self, symbol: str, timeframe: Timeframe, start_epoch: int, end_epoch: int
    ) -> list[int]:
        stored = self._bars.get((symbol, timeframe), {})
        return sorted(t for t in stored if start_epoch <= t <= end_epoch)

    async def upsert_bars(
        self, symbol: str, timeframe: Timeframe, bars: Sequence[Bar]
    ) -> int:
        stored = self._bars.setdefault((symbol, timeframe), {})
        written = 0
        for bar in bars:
            if stored.get(bar.time) != bar:
                stored[bar.time] = bar
                written += 1
        return written


@pytest.fixture
def window() -> tuple[int, int]:
    """A fixed backtest window; fetch starts are derived from warm-up."""
    return (1_700_000_000, 1_700_000_000 + 3 * 7 * 24 * 3600)


def _full_grids(window: tuple[int, int]) -> dict[Timeframe, list[int]]:
    start_s, end_s = window
    fetch_map = required_fetch_start(start_s)
    return {
        tf: _grid(fetch_map[tf], end_s, tf) for tf in ("H4", "H1", "M15")  # type: ignore[misc]
    }


def _make_service(
    repo: FakeOhlcRepository, broker: FakeRangeBroker | None, **kwargs: object
) -> HistoryBackfillService:
    return HistoryBackfillService(repo, broker, **kwargs)  # type: ignore[arg-type]


async def test_full_coverage_does_zero_broker_calls(window: tuple[int, int]) -> None:
    repo, fake = FakeOhlcRepository(), FakeMt5()
    grids = _full_grids(window)
    for tf, times in grids.items():
        await repo.upsert_bars(SYMBOL, tf, _bars(times))
        _seed_fake(fake, tf, times)
    broker = FakeRangeBroker(fake)

    report = await _make_service(repo, broker).ensure_coverage(SYMBOL, *window)

    assert isinstance(report, BackfillReport)
    assert broker.calls == []
    assert report.truncated is False
    assert report.errors == []
    for tf in ("H4", "H1", "M15"):
        assert report.per_tf[tf]["fetched"] == 0
        assert report.per_tf[tf]["reused"] == len(grids[tf])  # type: ignore[index]
        assert report.per_tf[tf]["missing_intervals"] == []


async def test_partial_two_of_three_weeks_fetches_only_missing_prefix(
    window: tuple[int, int],
) -> None:
    start_s, end_s = window
    repo, fake = FakeOhlcRepository(), FakeMt5()
    fetch_start = required_fetch_start(start_s)["H1"]
    full = _grid(fetch_start, end_s, "H1")
    # Only the last two thirds of the window are cached; the first third is missing.
    cut = len(full) // 3
    await repo.upsert_bars(SYMBOL, "H1", _bars(full[cut:]))
    _seed_fake(fake, "H1", full)
    broker = FakeRangeBroker(fake)

    report = await _make_service(repo, broker).ensure_coverage(
        SYMBOL, start_s, end_s, timeframes=("H1",)
    )

    assert broker.calls == [("H1", fetch_start, full[cut] - 1, SYMBOL)]
    assert report.per_tf["H1"]["missing_intervals"] == [(fetch_start, full[cut] - 1)]
    assert report.per_tf["H1"]["fetched"] == cut
    assert report.per_tf["H1"]["reused"] == len(full) - cut
    assert report.truncated is False
    # The cache now holds the full contiguous grid with no duplicates.
    assert await repo.get_times(SYMBOL, "H1", fetch_start, end_s) == full


async def test_empty_db_fetches_full_window(window: tuple[int, int]) -> None:
    start_s, end_s = window
    repo, fake = FakeOhlcRepository(), FakeMt5()
    fetch_start = required_fetch_start(start_s)["H1"]
    full = _grid(fetch_start, end_s, "H1")
    _seed_fake(fake, "H1", full)
    broker = FakeRangeBroker(fake)

    report = await _make_service(repo, broker).ensure_coverage(
        SYMBOL, start_s, end_s, timeframes=("H1",)
    )

    assert broker.calls == [("H1", fetch_start, end_s, SYMBOL)]
    assert report.per_tf["H1"]["fetched"] == len(full)
    assert report.per_tf["H1"]["reused"] == 0
    assert await repo.get_times(SYMBOL, "H1", fetch_start, end_s) == full


async def test_broker_none_truncates_gracefully(window: tuple[int, int]) -> None:
    repo = FakeOhlcRepository()

    report = await _make_service(repo, None).ensure_coverage(SYMBOL, *window)

    assert report.truncated is True
    assert len(report.errors) == 3
    for tf in ("H4", "H1", "M15"):
        assert report.per_tf[tf]["fetched"] == 0
        assert report.per_tf[tf]["reused"] == 0
        assert report.per_tf[tf]["missing_intervals"] != []


async def test_second_run_after_fill_does_zero_calls(window: tuple[int, int]) -> None:
    start_s, end_s = window
    repo, fake = FakeOhlcRepository(), FakeMt5()
    grids = _full_grids(window)
    for tf, times in grids.items():
        _seed_fake(fake, tf, times)
    broker = FakeRangeBroker(fake)
    service = _make_service(repo, broker)

    first = await service.ensure_coverage(SYMBOL, start_s, end_s)
    assert all(first.per_tf[tf]["fetched"] > 0 for tf in ("H4", "H1", "M15"))
    calls_after_first = len(broker.calls)
    assert calls_after_first > 0

    second = await service.ensure_coverage(SYMBOL, start_s, end_s)

    assert len(broker.calls) == calls_after_first
    assert second.truncated is False
    assert second.errors == []
    for tf in ("H4", "H1", "M15"):
        assert second.per_tf[tf]["fetched"] == 0
        assert second.per_tf[tf]["reused"] == len(grids[tf])  # type: ignore[index]


async def test_broker_error_marks_truncated_but_continues(window: tuple[int, int]) -> None:
    repo, fake = FakeOhlcRepository(), FakeMt5()
    grids = _full_grids(window)
    for tf, times in grids.items():
        _seed_fake(fake, tf, times)
    broker = FakeRangeBroker(fake, fail_on={"H1"})

    report = await _make_service(repo, broker).ensure_coverage(SYMBOL, *window)

    assert report.truncated is True
    assert any("H1" in error for error in report.errors)
    assert report.per_tf["H1"]["fetched"] == 0
    assert report.per_tf["H4"]["fetched"] > 0
    assert report.per_tf["M15"]["fetched"] > 0
    assert any(call[0] == "H4" for call in broker.calls)
    assert any(call[0] == "M15" for call in broker.calls)


async def test_cancel_check_aborts_with_cancelled(window: tuple[int, int]) -> None:
    repo, fake = FakeOhlcRepository(), FakeMt5()
    broker = FakeRangeBroker(fake)
    service = _make_service(repo, broker)

    with pytest.raises(asyncio.CancelledError):
        await service.ensure_coverage(SYMBOL, *window, cancel_check=lambda: True)


async def test_on_progress_called_per_interval(window: tuple[int, int]) -> None:
    start_s, end_s = window
    repo, fake = FakeOhlcRepository(), FakeMt5()
    fetch_start = required_fetch_start(start_s)["H1"]
    _seed_fake(fake, "H1", _grid(fetch_start, end_s, "H1"))
    broker = FakeRangeBroker(fake)
    progress: list[tuple[str, int, int]] = []

    await _make_service(repo, broker).ensure_coverage(
        SYMBOL,
        start_s,
        end_s,
        timeframes=("H1",),
        on_progress=lambda tf, done, total: progress.append((tf, done, total)),
    )

    assert progress == [("H1", 1, 1)]


async def test_async_on_progress_is_awaited_before_returning(window: tuple[int, int]) -> None:
    """An async callback must be drained before ``ensure_coverage`` returns.

    Regression: the callback used to be fire-and-forget (``create_task``), so a
    late progress write could land *after* the caller's final write and clobber
    it — the runner's backfill provenance is written from this callback.
    """
    start_s, end_s = window
    repo, fake = FakeOhlcRepository(), FakeMt5()
    fetch_start = required_fetch_start(start_s)["H1"]
    _seed_fake(fake, "H1", _grid(fetch_start, end_s, "H1"))
    broker = FakeRangeBroker(fake)
    progress: list[tuple[str, int, int]] = []

    async def on_progress(tf: str, done: int, total: int) -> None:
        await asyncio.sleep(0)  # force a suspension point
        progress.append((tf, done, total))

    await _make_service(repo, broker).ensure_coverage(
        SYMBOL,
        start_s,
        end_s,
        timeframes=("H1",),
        on_progress=on_progress,
    )

    # Drained in order: no pending task can append after this returns.
    assert progress == [("H1", 1, 1)]
