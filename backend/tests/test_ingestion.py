"""Tests for ``app.market.ingestion`` driven by the scriptable ``FakeMt5``.

The local ``pipeline_env`` fixture wires a real ``Mt5Worker``/``Mt5Client`` over
``FakeMt5`` to an ``IngestionPipeline`` and the Mongo repositories from the shared
``test_db`` fixture. Tests script ticks, start the pipeline, and poll ``wait_until``
rather than sleeping for a fixed interval.
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable, Sequence
from types import SimpleNamespace

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from app.broker.base import Bar, TickData
from app.broker.mt5_client import Mt5Client
from app.broker.mt5_worker import Mt5Worker
from app.db.models import TickDoc
from app.db.repositories import OhlcRepository, TickRepository
from app.market.aggregator import BarAggregator, CompletedBar
from app.market.ingestion import IngestionPipeline
from app.services.broadcaster import Broadcaster
from app.settings import Settings
from app.timeframes import Timeframe
from tests.fake_mt5 import FakeMt5, make_symbol_info, make_tick

GOLD = "XAUUSD-VIP"


async def wait_until(pred: Callable[[], bool], timeout: float = 3.0) -> bool:
    """Poll ``pred`` every 20 ms until it is true or ``timeout`` elapses."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return pred()


def _script_ticks(
    fake: FakeMt5,
    symbol: str,
    start_ms: int,
    count: int,
    *,
    step_ms: int = 1000,
    bid: float = 2000.0,
) -> list[int]:
    """Queue ``count`` increasing ticks and return their ``time_msc`` values."""
    stamps = [start_ms + index * step_ms for index in range(count)]
    fake.ticks[symbol] = [
        make_tick(symbol, stamp, bid + index * 0.1, bid + index * 0.1 + 0.5)
        for index, stamp in enumerate(stamps)
    ]
    return stamps


@pytest.fixture
async def pipeline_env(
    test_db: AsyncDatabase[dict[str, object]],
    test_db_name: str,
) -> AsyncIterator[SimpleNamespace]:
    """Wire a fake-backed client, aggregator, broadcaster and repositories."""
    settings = Settings(
        mongodb_db=test_db_name,
        tick_poll_ms=10,
        account_snapshot_ms=30,
        mt5_login=None,
        mt5_password=None,
        mt5_server=None,
        mt5_server_utc_offset_hours=0.0,
    )
    fake = FakeMt5()
    fake.specs[GOLD] = make_symbol_info(GOLD)
    worker = Mt5Worker(settings, [GOLD], fake, init_retry_seconds=0.01)
    client = Mt5Client(settings, [GOLD], worker)
    await client.connect()

    aggregator = BarAggregator()
    broadcaster = Broadcaster(queue_size=500)
    ohlc = OhlcRepository(test_db)
    ticks = TickRepository(test_db)
    pipeline = IngestionPipeline(
        client=client,
        aggregator=aggregator,
        ohlc_repo=ohlc,
        tick_repo=ticks,
        broadcaster=broadcaster,
        settings=settings,
    )
    env = SimpleNamespace(
        pipeline=pipeline,
        broadcaster=broadcaster,
        fake=fake,
        worker=worker,
        client=client,
        ohlc=ohlc,
        ticks=ticks,
        settings=settings,
    )
    try:
        yield env
    finally:
        await pipeline.stop()
        await client.shutdown()


async def test_ticks_are_persisted_in_one_batch(pipeline_env: SimpleNamespace) -> None:
    env = pipeline_env
    _script_ticks(env.fake, GOLD, 1_700_000_000_000, 20)
    await env.pipeline.start()
    assert await wait_until(lambda: env.pipeline.stats().ticks_ingested >= 20)
    await env.pipeline.stop()
    assert await env.ticks.count(GOLD) == 20
    assert env.pipeline.stats().ticks_ingested == 20


async def test_completed_bars_are_upserted(pipeline_env: SimpleNamespace) -> None:
    env = pipeline_env
    base = int(time.time()) // 60 * 60 * 1000
    _script_ticks(env.fake, GOLD, base, 70)
    await env.pipeline.start()
    assert await wait_until(lambda: env.pipeline.stats().bars_written >= 1)
    await env.pipeline.stop()
    assert await env.ohlc.count(GOLD, "M1") >= 1


async def test_tick_events_are_broadcast(pipeline_env: SimpleNamespace) -> None:
    env = pipeline_env
    sub = env.broadcaster.subscribe()
    stamps = _script_ticks(env.fake, GOLD, 1_700_000_000_000, 5)
    await env.pipeline.start()
    assert await wait_until(lambda: sub.qsize > 0)
    envelope = sub.get_nowait()
    assert envelope is not None
    assert envelope.type == "tick"
    assert set(envelope.payload["tick"]) == {"symbol", "bid", "ask", "timestamp"}
    assert envelope.payload["tick"]["timestamp"] == stamps[0]


async def test_snapshot_provider_none_skips_snapshots(pipeline_env: SimpleNamespace) -> None:
    env = pipeline_env
    sub = env.broadcaster.subscribe()
    _script_ticks(env.fake, GOLD, 1_700_000_000_000, 5)
    pipeline = IngestionPipeline(
        client=env.client,
        aggregator=BarAggregator(),
        ohlc_repo=env.ohlc,
        tick_repo=env.ticks,
        broadcaster=env.broadcaster,
        settings=env.settings,
        snapshot_provider=None,
    )
    await pipeline.start()
    try:
        assert await wait_until(lambda: pipeline.stats().ticks_ingested >= 5)
    finally:
        await pipeline.stop()
    events = []
    while (event := sub.get_nowait()) is not None:
        events.append(event)
    assert events
    assert all(event.type != "account_snapshot" for event in events)


async def test_stats_reflect_activity(pipeline_env: SimpleNamespace) -> None:
    env = pipeline_env
    stamps = _script_ticks(env.fake, GOLD, 1_700_000_000_000, 5)
    await env.pipeline.start()
    assert await wait_until(lambda: env.pipeline.stats().ticks_ingested >= 5)
    stats = env.pipeline.stats()
    assert stats.last_tick_epoch_ms == stamps[-1]
    assert isinstance(stats.queue_depth, int)
    assert stats.queue_depth >= 0


async def test_snapshot_published_on_cadence(pipeline_env: SimpleNamespace) -> None:
    env = pipeline_env
    payload = {
        "account": {"balance": 100_000.0},
        "formingCandle": None,
        "lastCompletedCandle": None,
    }

    async def provider() -> dict[str, object]:
        return payload

    settings = env.settings.model_copy(update={"account_snapshot_ms": 20})
    pipeline = IngestionPipeline(
        client=env.client,
        aggregator=BarAggregator(),
        ohlc_repo=env.ohlc,
        tick_repo=env.ticks,
        broadcaster=env.broadcaster,
        settings=settings,
        snapshot_provider=provider,
    )
    sub = env.broadcaster.subscribe()
    _script_ticks(env.fake, GOLD, 1_700_000_000_000, 5)
    await pipeline.start()
    events = []

    def _snapshot_seen() -> bool:
        while (event := sub.get_nowait()) is not None:
            events.append(event)
        return any(event.type == "account_snapshot" for event in events)

    try:
        assert await wait_until(_snapshot_seen)
    finally:
        await pipeline.stop()
    snapshots = [event for event in events if event.type == "account_snapshot"]
    assert snapshots
    assert snapshots[0].payload == payload


class _FlakyTickRepository:
    """Proxy around a real ``TickRepository`` whose first insert fails."""

    def __init__(self, inner: TickRepository) -> None:
        self._inner = inner
        self.calls = 0

    async def insert_ticks(self, ticks: Sequence[TickDoc]) -> int:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("boom")
        return await self._inner.insert_ticks(ticks)

    async def count(self, symbol: str) -> int:
        return await self._inner.count(symbol)


async def test_ingestion_survives_repository_error(pipeline_env: SimpleNamespace) -> None:
    env = pipeline_env
    flaky = _FlakyTickRepository(env.ticks)
    pipeline = IngestionPipeline(
        client=env.client,
        aggregator=BarAggregator(),
        ohlc_repo=env.ohlc,
        tick_repo=flaky,
        broadcaster=env.broadcaster,
        settings=env.settings,
    )
    _script_ticks(env.fake, GOLD, 1_700_000_000_000, 100)
    await pipeline.start()
    try:
        assert await wait_until(lambda: pipeline.stats().dropped_batches >= 1, timeout=5.0)
        assert await wait_until(lambda: pipeline.stats().ticks_ingested >= 1, timeout=5.0)
        assert pipeline._task is not None
        assert not pipeline._task.done()
    finally:
        await pipeline.stop()


async def test_stop_is_clean_and_idempotent(pipeline_env: SimpleNamespace) -> None:
    env = pipeline_env
    _script_ticks(env.fake, GOLD, 1_700_000_000_000, 5)
    await env.pipeline.start()
    task = env.pipeline._task
    assert task is not None
    await env.pipeline.stop()
    assert task.done()
    await asyncio.wait_for(env.pipeline.stop(), timeout=2)


async def test_gold_m5_candles_returns_contract_shape(pipeline_env: SimpleNamespace) -> None:
    env = pipeline_env
    base = int(time.time()) // 300 * 300 * 1000
    _script_ticks(env.fake, GOLD, base, 302)
    await env.pipeline.start()
    assert await wait_until(lambda: env.pipeline.stats().ticks_ingested >= 302, timeout=15.0)
    forming, last_completed = env.pipeline.gold_m5_candles()
    assert forming is not None or last_completed is None
    if forming is not None:
        for attribute in ("time", "open", "high", "low", "close", "volume"):
            assert hasattr(forming, attribute)


# ---------------------------------------------------------------------------
# _persist: independent tick/bar persistence, bounded bar retry, dropped-bars
# ---------------------------------------------------------------------------


class _RecordingTickRepository:
    """In-memory ``TickRepository`` double that can be told to fail."""

    def __init__(self, *, fail_times: int = 0) -> None:
        self.batches: list[list[TickDoc]] = []
        self.fail_times = fail_times

    async def insert_ticks(self, ticks: Sequence[TickDoc]) -> int:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("tick write boom")
        self.batches.append(list(ticks))
        return len(ticks)


class _RecordingOhlcRepository:
    """In-memory ``OhlcRepository`` double that can be told to fail N calls."""

    def __init__(self, *, fail_times: int = 0) -> None:
        self.writes: dict[tuple[str, Timeframe], list[list[Bar]]] = {}
        self.fail_times = fail_times

    async def upsert_bars(self, symbol: str, timeframe: Timeframe, bars: Sequence[Bar]) -> int:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("bar write boom")
        self.writes.setdefault((symbol, timeframe), []).append(list(bars))
        return len(bars)

    def bars(self, symbol: str, timeframe: Timeframe) -> list[Bar]:
        """Flatten every successful write for one pair, in write order."""
        return [bar for batch in self.writes.get((symbol, timeframe), []) for bar in batch]


def _make_pipeline(
    env: SimpleNamespace,
    *,
    tick_repo: object,
    ohlc_repo: object,
    aggregator: BarAggregator | None = None,
) -> IngestionPipeline:
    """Build an ``IngestionPipeline`` directly on the supplied repo doubles."""
    return IngestionPipeline(
        client=env.client,
        aggregator=aggregator if aggregator is not None else BarAggregator(),
        ohlc_repo=ohlc_repo,  # type: ignore[arg-type]
        tick_repo=tick_repo,  # type: ignore[arg-type]
        broadcaster=env.broadcaster,
        settings=env.settings,
    )


def _completed(bar: Bar, timeframe: Timeframe = "M15") -> CompletedBar:
    return CompletedBar(symbol=GOLD, timeframe=timeframe, bar=bar)


def _ticks(count: int, base_ms: int = 1_700_000_000_000) -> list[TickData]:
    return [
        TickData(symbol=GOLD, epoch_ms=base_ms + i * 1000, bid=2000.0, ask=2000.5)
        for i in range(count)
    ]


BAR = Bar(time=1_700_000_000, open=2000.0, high=2001.0, low=1999.0, close=2000.5, volume=42)


async def test_persist_keeps_bars_when_tick_write_fails(pipeline_env: SimpleNamespace) -> None:
    ticks = _RecordingTickRepository(fail_times=1)
    ohlc = _RecordingOhlcRepository()
    pipeline = _make_pipeline(pipeline_env, tick_repo=ticks, ohlc_repo=ohlc)

    await pipeline._persist(_ticks(3), [_completed(BAR)])

    assert ohlc.bars(GOLD, "M15") == [BAR]
    stats = pipeline.stats()
    assert stats.dropped_batches == 1
    assert stats.dropped_bars == 0
    assert stats.bars_written == 1
    assert stats.ticks_ingested == 0


async def test_persist_retries_bar_write_once(pipeline_env: SimpleNamespace) -> None:
    ticks = _RecordingTickRepository()
    ohlc = _RecordingOhlcRepository(fail_times=1)
    pipeline = _make_pipeline(pipeline_env, tick_repo=ticks, ohlc_repo=ohlc)

    await pipeline._persist(_ticks(3), [_completed(BAR)])

    assert ohlc.bars(GOLD, "M15") == [BAR]
    stats = pipeline.stats()
    assert stats.dropped_bars == 0
    assert stats.bars_written == 1
    assert stats.ticks_ingested == 3


async def test_persist_counts_dropped_bars_after_exhausted_retry(
    pipeline_env: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    ticks = _RecordingTickRepository()
    ohlc = _RecordingOhlcRepository(fail_times=99)
    pipeline = _make_pipeline(pipeline_env, tick_repo=ticks, ohlc_repo=ohlc)

    with caplog.at_level(logging.ERROR, logger="app.market.ingestion"):
        await pipeline._persist(_ticks(3), [_completed(BAR)])

    assert ohlc.bars(GOLD, "M15") == []
    stats = pipeline.stats()
    assert stats.dropped_bars == 1
    assert stats.bars_written == 0
    assert stats.ticks_ingested == 3
    assert len(ticks.batches[0]) == 3
    failed = [record for record in caplog.records if "bars dropped" in record.getMessage()]
    assert failed
    assert getattr(failed[0], "bar_times", None) == [BAR.time]


async def test_persist_happy_path_writes_each_group_once(pipeline_env: SimpleNamespace) -> None:
    ticks = _RecordingTickRepository()
    ohlc = _RecordingOhlcRepository()
    pipeline = _make_pipeline(pipeline_env, tick_repo=ticks, ohlc_repo=ohlc)

    bars = [
        _completed(Bar(time=1_700_000_000, open=1.0, high=1.0, low=1.0, close=1.0, volume=1), "M1"),
        _completed(Bar(time=1_700_000_300, open=2.0, high=2.0, low=2.0, close=2.0, volume=2), "M5"),
    ]
    await pipeline._persist(_ticks(2), bars)

    # Exactly one tick-batch write and exactly one upsert per bar group: no retries.
    assert len(ticks.batches) == 1
    assert ohlc.writes[(GOLD, "M1")] == [[bars[0].bar]]
    assert ohlc.writes[(GOLD, "M5")] == [[bars[1].bar]]
    stats = pipeline.stats()
    assert stats.bars_written == 2
    assert stats.dropped_bars == 0
    assert stats.dropped_batches == 0


async def test_persist_never_writes_an_aggregator_h4_bar(pipeline_env: SimpleNamespace) -> None:
    """MT5 owns H4; the aggregator must not emit a competing, persistable H4 bar."""
    ticks_repo = _RecordingTickRepository()
    ohlc = _RecordingOhlcRepository()
    aggregator = BarAggregator()
    pipeline = _make_pipeline(
        pipeline_env, tick_repo=ticks_repo, ohlc_repo=ohlc, aggregator=aggregator
    )

    boundary = 1_700_006_400  # aligned to M1/M5/M15/H1/H4
    drained = [
        TickData(symbol=GOLD, epoch_ms=(boundary - 60) * 1000, bid=2000.0, ask=2000.5),
        TickData(symbol=GOLD, epoch_ms=boundary * 1000, bid=2001.0, ask=2001.5),
    ]
    completed = [item for tick in drained for item in aggregator.add_tick(tick)]

    assert {item.timeframe for item in completed} == {"M1", "M5", "M15", "H1"}
    await pipeline._persist(drained, completed)

    assert ohlc.bars(GOLD, "H1")  # the higher timeframes are still written
    assert all(timeframe != "H4" for _, timeframe in ohlc.writes)
