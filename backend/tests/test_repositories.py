"""Tests for the MongoDB repository layer.

These run against the local MongoDB service through the shared ``test_db``
fixture (a clean, session-unique database dropped after every test). The fixture
skips when Mongo is unreachable, so the module is safe on a machine without it.

Extra fixtures live here on purpose: ``conftest.py`` is owned by the foundation
wave and must not be edited.
"""

from collections.abc import Mapping
from datetime import UTC
from typing import Any

import pytest
from pymongo.errors import DuplicateKeyError

from app.broker.base import Bar, TickData
from app.db.client import MongoDatabase
from app.db.collections import (
    CONFIG,
    CONFIG_VERSIONS,
    RUNTIME_STATE,
    TICKS_OHLC,
    TICKS_RAW,
    ensure_indexes,
)
from app.db.models import (
    DEFAULT_RISK_CONFIG,
    ConfigDiff,
    ConfigVersionDoc,
    RiskConfig,
    RuntimeStateDoc,
    TickDoc,
)
from app.db.repositories import (
    ConfigRepository,
    ConfigVersionRepository,
    OhlcRepository,
    RuntimeStateRepository,
    TickRepository,
)
from app.timeutil import SECONDS_PER_DAY, as_utc, epoch_ms_to_utc

GOLD = "XAUUSD-VIP"
DXY = "USDX."
TTL_DAYS = 90
EPOCH_MS = 1_700_000_000_123


def make_bar(time: int, close: float = 2000.0) -> Bar:
    """Build a bar whose OHLC values are distinct enough to detect in-place updates."""
    return Bar(
        time=time, open=close - 1.0, high=close + 1.0, low=close - 2.0, close=close, volume=7
    )


def index_by_key(info: Mapping[str, Any], key: list[tuple[str, int]]) -> dict[str, Any]:
    """Return the index document whose key matches ``key``, or fail the test."""
    for spec in info.values():
        if spec.get("key") == key:
            return dict(spec)
    raise AssertionError(f"no index with key {key!r} in {sorted(info)}")


# ---------------------------------------------------------------------------
# OhlcRepository
# ---------------------------------------------------------------------------


async def test_upsert_bars_is_idempotent_and_updates_in_place(test_db: MongoDatabase) -> None:
    repo = OhlcRepository(test_db)
    bars = [make_bar(0), make_bar(300), make_bar(600)]

    assert await repo.upsert_bars(GOLD, "M5", bars) == 3
    assert await repo.count(GOLD, "M5") == 3

    # Identical input: nothing inserted, nothing modified, no duplicates.
    assert await repo.upsert_bars(GOLD, "M5", bars) == 0
    assert await repo.count(GOLD, "M5") == 3

    # A changed bar for an existing key updates in place.
    assert await repo.upsert_bars(GOLD, "M5", [make_bar(300, close=1999.5)]) == 1
    assert await repo.count(GOLD, "M5") == 3
    stored = await repo.get_latest(GOLD, "M5", 3)
    assert [bar.time for bar in stored] == [0, 300, 600]
    assert stored[1].close == 1999.5


async def test_upsert_bars_empty_input_is_a_noop(test_db: MongoDatabase) -> None:
    repo = OhlcRepository(test_db)
    assert await repo.upsert_bars(GOLD, "M5", []) == 0
    assert await repo.count(GOLD, "M5") == 0


async def test_get_range_returns_oldest_first_and_respects_bounds(test_db: MongoDatabase) -> None:
    repo = OhlcRepository(test_db)
    await repo.upsert_bars(GOLD, "M5", [make_bar(time) for time in (0, 300, 600, 900, 1200)])

    window = await repo.get_range(GOLD, "M5", 300, 900)
    assert [bar.time for bar in window] == [300, 600, 900]

    limited = await repo.get_range(GOLD, "M5", 0, 1200, limit=2)
    assert [bar.time for bar in limited] == [0, 300]

    assert await repo.get_range(GOLD, "M5", 0, 1200, limit=0) == []


async def test_get_latest_returns_newest_count_oldest_first(test_db: MongoDatabase) -> None:
    repo = OhlcRepository(test_db)
    await repo.upsert_bars(GOLD, "M5", [make_bar(time) for time in (0, 300, 600, 900, 1200)])

    latest = await repo.get_latest(GOLD, "M5", 3)
    assert [bar.time for bar in latest] == [600, 900, 1200]
    assert await repo.get_latest(GOLD, "M5", 0) == []


async def test_get_latest_before_returns_bars_strictly_before_cursor(
    test_db: MongoDatabase,
) -> None:
    repo = OhlcRepository(test_db)
    await repo.upsert_bars(GOLD, "M5", [make_bar(time) for time in (0, 300, 600, 900, 1200)])

    page = await repo.get_latest_before(GOLD, "M5", 600, 3)
    assert [bar.time for bar in page] == [0, 300]
    assert await repo.get_latest_before(GOLD, "M5", 600, 0) == []


async def test_get_latest_before_older_than_all_history_returns_empty(
    test_db: MongoDatabase,
) -> None:
    repo = OhlcRepository(test_db)
    await repo.upsert_bars(GOLD, "M5", [make_bar(time) for time in (300, 600, 900)])

    assert await repo.get_latest_before(GOLD, "M5", 300, 10) == []
    assert await repo.get_latest_before(GOLD, "M5", 0, 10) == []


async def test_count_respects_symbol_and_timeframe_filter(test_db: MongoDatabase) -> None:
    repo = OhlcRepository(test_db)
    await repo.upsert_bars(GOLD, "M5", [make_bar(0), make_bar(300)])
    await repo.upsert_bars(GOLD, "M15", [make_bar(0)])
    await repo.upsert_bars(DXY, "M5", [make_bar(0), make_bar(300), make_bar(600)])

    assert await repo.count(GOLD, "M5") == 2
    assert await repo.count(GOLD, "M15") == 1
    assert await repo.count(DXY, "M5") == 3
    assert await repo.count(GOLD, "H1") == 0


# ---------------------------------------------------------------------------
# TickRepository
# ---------------------------------------------------------------------------


async def test_insert_ticks_stores_aware_utc_ts_and_exact_epoch_ms(test_db: MongoDatabase) -> None:
    repo = TickRepository(test_db)
    tick = TickDoc.from_tick(TickData(symbol=GOLD, epoch_ms=EPOCH_MS, bid=2000.1, ask=2000.3))
    assert tick.ts.tzinfo is UTC

    assert await repo.insert_ticks([tick]) == 1
    assert await repo.count(GOLD) == 1

    stored = await test_db[TICKS_RAW].find_one({"symbol": GOLD})
    assert stored is not None
    # pymongo decodes BSON dates as naive UTC by default; normalize before comparing.
    assert as_utc(stored["ts"]) == epoch_ms_to_utc(EPOCH_MS)
    assert stored["epochMs"] == EPOCH_MS
    assert stored["bid"] == 2000.1
    assert stored["ask"] == 2000.3


async def test_insert_ticks_batches_and_counts(test_db: MongoDatabase) -> None:
    repo = TickRepository(test_db)
    ticks = [
        TickDoc.from_tick(TickData(symbol=GOLD, epoch_ms=EPOCH_MS + index, bid=1.0, ask=1.1))
        for index in range(5)
    ]
    assert await repo.insert_ticks(ticks) == 5
    assert await repo.count(GOLD) == 5
    assert await repo.count(DXY) == 0
    assert await repo.insert_ticks([]) == 0


# ---------------------------------------------------------------------------
# RuntimeStateRepository
# ---------------------------------------------------------------------------


async def test_runtime_state_get_returns_defaults_when_absent(test_db: MongoDatabase) -> None:
    repo = RuntimeStateRepository(test_db)
    state = await repo.get()
    assert state.systemState == "running"
    assert state.peakEquity == 0.0
    assert state.pausedAt is None
    assert state.dayBaseline is None


async def test_runtime_state_round_trips_and_stays_singleton(test_db: MongoDatabase) -> None:
    repo = RuntimeStateRepository(test_db)
    saved = RuntimeStateDoc(
        systemState="paused",
        pausedAt=EPOCH_MS,
        pausedReason="kill switch",
        peakEquity=12_345.67,
        dayBaseline=12_000.0,
        dayKey="2026-09-16",
    )
    await repo.save(saved)
    assert await repo.get() == saved

    await repo.save(saved)
    assert await test_db[RUNTIME_STATE].count_documents({}) == 1
    assert await repo.get() == saved


# ---------------------------------------------------------------------------
# ConfigRepository
# ---------------------------------------------------------------------------


async def test_config_get_current_is_none_when_unset(test_db: MongoDatabase) -> None:
    repo = ConfigRepository(test_db)
    assert await repo.get_current() is None


async def test_config_round_trips_and_stays_singleton(test_db: MongoDatabase) -> None:
    repo = ConfigRepository(test_db)
    await repo.save_current(DEFAULT_RISK_CONFIG)
    assert await repo.get_current() == DEFAULT_RISK_CONFIG

    changed = RiskConfig(
        riskPerTradePct=2.5,
        dailyLossCapPct=5,
        drawdownGatePct=6,
        openRiskCapPct=4,
        maxPositionPct=4,
        kellyFraction=0.5,
        atrPeriod=21,
        coolingOffHours=12,
        trailingStopEnabled=True,
    )
    await repo.save_current(changed)
    assert await repo.get_current() == changed
    assert await test_db[CONFIG].count_documents({}) == 1


# ---------------------------------------------------------------------------
# ConfigVersionRepository
# ---------------------------------------------------------------------------


async def test_config_versions_are_newest_first_and_respect_limit(test_db: MongoDatabase) -> None:
    repo = ConfigVersionRepository(test_db)
    for index in range(3):
        await repo.append(
            ConfigVersionDoc(
                changedAt=EPOCH_MS + index,
                diffs=[ConfigDiff(param="riskPerTradePct", from_=1, to=index + 1)],
                reason=f"change {index}",
            )
        )

    recent = await repo.list_recent()
    assert [version.changedAt for version in recent] == [
        EPOCH_MS + 2,
        EPOCH_MS + 1,
        EPOCH_MS,
    ]
    assert recent[0].reason == "change 2"
    assert recent[0].diffs[0].param == "riskPerTradePct"

    assert [version.changedAt for version in await repo.list_recent(limit=2)] == [
        EPOCH_MS + 2,
        EPOCH_MS + 1,
    ]
    assert await repo.list_recent(limit=0) == []
    assert await test_db[CONFIG_VERSIONS].count_documents({}) == 3


# ---------------------------------------------------------------------------
# Index integration
# ---------------------------------------------------------------------------


async def test_ensure_indexes_creates_unique_bar_key_and_raw_tick_ttl(
    test_db: MongoDatabase,
) -> None:
    await ensure_indexes(test_db, TTL_DAYS)

    bar_index = index_by_key(
        await test_db[TICKS_OHLC].index_information(),
        [("symbol", 1), ("timeframe", 1), ("time", 1)],
    )
    assert bar_index.get("unique") is True

    ttl_index = index_by_key(await test_db[TICKS_RAW].index_information(), [("ts", 1)])
    assert ttl_index.get("expireAfterSeconds") == TTL_DAYS * SECONDS_PER_DAY


async def test_unique_bar_key_rejects_a_duplicate_insert(test_db: MongoDatabase) -> None:
    await ensure_indexes(test_db, TTL_DAYS)
    document = {
        "symbol": GOLD,
        "timeframe": "M5",
        "time": 0,
        "open": 1.0,
        "high": 1.0,
        "low": 1.0,
        "close": 1.0,
        "volume": 1,
    }
    await test_db[TICKS_OHLC].insert_one(dict(document))
    with pytest.raises(DuplicateKeyError):
        await test_db[TICKS_OHLC].insert_one(dict(document))
