"""Dated calendar snapshot archive tests (post-mortem §7.3, remediation P0-6).

Zero IO: an in-memory fake db (local fixtures only — conftest.py is
foundation-owned) exercises :class:`NewsCache`'s archive write/read alongside the
unchanged last-good path. Covers: both writes per save, same-day replace vs
new-day append, ``load_calendar`` regression guard, ``list_calendar_snapshots``
ordering/filtering/limit + malformed skipping, archive-failure isolation, and
the Sep-24 overwrite scenario the archive exists to make provable.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from app.news.cache import (
    CALENDAR_CACHE_KEY,
    CALENDAR_HISTORY_COLLECTION,
    NEWS_CACHE_COLLECTION,
    NewsCache,
    calendar_snapshot_key,
)

_SEP24 = datetime(2026, 9, 24, 13, 0, tzinfo=UTC)
_SEP25 = datetime(2026, 9, 25, 13, 0, tzinfo=UTC)


def _matches(doc: dict[str, Any], query: dict[str, Any]) -> bool:
    for key, expected in query.items():
        actual = doc.get(key)
        if isinstance(expected, dict):
            if "$gte" in expected and (actual is None or actual < expected["$gte"]):
                return False
            if "$lte" in expected and (actual is None or actual > expected["$lte"]):
                return False
        elif actual != expected:
            return False
    return True


class _Cursor:
    def __init__(self, documents: list[dict[str, Any]]) -> None:
        self._documents = documents

    def sort(self, key: str, direction: int) -> _Cursor:
        self._documents = sorted(
            self._documents, key=lambda doc: doc.get(key, ""), reverse=direction < 0
        )
        return self

    def limit(self, limit: int) -> _Cursor:
        self._documents = self._documents[:limit]
        return self

    async def to_list(self, length: int) -> list[dict[str, Any]]:
        return self._documents[:length]


class FakeCollection:
    """find_one / update_one($set, upsert) / find().sort().limit().to_list()."""

    def __init__(self) -> None:
        self.documents: list[dict[str, Any]] = []
        self.indexes: list[list[tuple[str, int]]] = []

    async def create_index(
        self,
        keys: list[tuple[str, int]],
        *,
        unique: bool = False,
        name: str | None = None,
    ) -> str:
        self.indexes.append(keys)
        return name or "_".join(key for key, _ in keys)

    async def update_one(
        self, query: dict[str, Any], update: dict[str, Any], upsert: bool = False
    ) -> None:
        for doc in self.documents:
            if _matches(doc, query):
                doc.update(update.get("$set", {}))
                return
        if upsert:
            merged = dict(query)
            merged.update(update.get("$set", {}))
            self.documents.append(merged)

    async def find_one(self, query: dict[str, Any]) -> dict[str, Any] | None:
        for doc in self.documents:
            if _matches(doc, query):
                return doc
        return None

    def find(self, query: dict[str, Any]) -> _Cursor:
        return _Cursor([doc for doc in self.documents if _matches(doc, query)])


class FakeDB:
    """Routes collection names; ``failing`` collections raise on every write."""

    def __init__(self, *, failing: set[str] | None = None) -> None:
        self.collections: dict[str, FakeCollection] = {}
        self.failing = failing or set()

    def __getitem__(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())


class RaisingArchiveDB(FakeDB):
    """news_cache writes fine; the archive collection raises (isolation test)."""

    def __getitem__(self, name: str) -> Any:
        if name == CALENDAR_HISTORY_COLLECTION:
            return _RaisingCollection()
        return super().__getitem__(name)


class _RaisingCollection:
    async def update_one(
        self, query: dict[str, Any], update: dict[str, Any], upsert: bool = False
    ) -> None:
        raise RuntimeError("archive unavailable")


def _row(title: str) -> dict[str, Any]:
    return {"title": title, "country": "USD", "impact": "High"}


async def test_save_calendar_writes_last_good_and_one_snapshot() -> None:
    db = FakeDB()
    cache = NewsCache(db)
    await cache.save_calendar([_row("CPI")], now=_SEP24)

    last_good = await db[NEWS_CACHE_COLLECTION].find_one({"key": CALENDAR_CACHE_KEY})
    assert last_good is not None
    assert last_good["payload"] == [_row("CPI")]

    history = db[CALENDAR_HISTORY_COLLECTION].documents
    assert len(history) == 1
    assert history[0]["key"] == calendar_snapshot_key(date(2026, 9, 24))
    assert history[0]["snapshot_date"] == "2026-09-24"
    assert history[0]["fetched_at"] == _SEP24
    assert history[0]["payload"] == [_row("CPI")]


async def test_same_day_refetch_replaces_but_new_day_appends() -> None:
    db = FakeDB()
    cache = NewsCache(db)
    await cache.save_calendar([_row("CPI")], now=_SEP24)
    await cache.save_calendar([_row("CPI-revised")], now=_SEP24.replace(hour=18))
    history = db[CALENDAR_HISTORY_COLLECTION].documents
    assert len(history) == 1
    assert history[0]["payload"] == [_row("CPI-revised")]

    await cache.save_calendar([_row("NFP")], now=_SEP25)
    history = db[CALENDAR_HISTORY_COLLECTION].documents
    assert len(history) == 2
    assert {row["snapshot_date"] for row in history} == {"2026-09-24", "2026-09-25"}


async def test_load_calendar_still_returns_newest_last_good() -> None:
    """Regression guard: the archive adds no change to the live read path."""
    db = FakeDB()
    cache = NewsCache(db)
    assert await cache.load_calendar() is None

    await cache.save_calendar([_row("CPI")], now=_SEP24)
    record = await cache.load_calendar()
    assert record is not None
    assert record.fetched_at == _SEP24
    assert record.payload == [_row("CPI")]

    await cache.save_calendar([_row("NFP")], now=_SEP25)
    record = await cache.load_calendar()
    assert record is not None
    assert record.fetched_at == _SEP25
    assert record.payload == [_row("NFP")]


async def test_list_calendar_snapshots_orders_filters_and_limits() -> None:
    db = FakeDB()
    cache = NewsCache(db)
    for offset, title in enumerate(("D1", "D2", "D3", "D4")):
        await cache.save_calendar([_row(title)], now=_SEP24.replace(day=21 + offset))

    all_rows = await cache.list_calendar_snapshots()
    assert [row.snapshot_date.isoformat() for row in all_rows] == [
        "2026-09-21",
        "2026-09-22",
        "2026-09-23",
        "2026-09-24",
    ]

    windowed = await cache.list_calendar_snapshots(
        from_date=date(2026, 9, 22), to_date=date(2026, 9, 23)
    )
    assert [row.snapshot_date.isoformat() for row in windowed] == [
        "2026-09-22",
        "2026-09-23",
    ]

    limited = await cache.list_calendar_snapshots(limit=2)
    assert len(limited) == 2


async def test_list_calendar_snapshots_skips_malformed_rows() -> None:
    db = FakeDB()
    cache = NewsCache(db)
    await cache.save_calendar([_row("CPI")], now=_SEP24)
    history = db[CALENDAR_HISTORY_COLLECTION]
    history.documents.append({"key": "bad-1", "snapshot_date": "not-a-date", "payload": []})
    history.documents.append(
        {"key": "bad-2", "snapshot_date": "2026-09-23", "payload": "oops", "fetched_at": _SEP24}
    )
    history.documents.append(
        {"key": "bad-3", "snapshot_date": "2026-09-22", "payload": [], "fetched_at": "not-a-time"}
    )

    rows = await cache.list_calendar_snapshots()
    assert [row.snapshot_date.isoformat() for row in rows] == ["2026-09-24"]


async def test_archive_write_failure_still_writes_last_good() -> None:
    db = RaisingArchiveDB()
    cache = NewsCache(db)
    await cache.save_calendar([_row("CPI")], now=_SEP24)

    last_good = await db[NEWS_CACHE_COLLECTION].find_one({"key": CALENDAR_CACHE_KEY})
    assert last_good is not None
    assert last_good["payload"] == [_row("CPI")]
    assert await cache.load_calendar() is not None
    assert await cache.list_calendar_snapshots() == []


async def test_sep24_payload_survives_sep25_overwrite() -> None:
    """The incident scenario: prove the Sep-24 calendar after Sep-25 replaced it."""
    db = FakeDB()
    cache = NewsCache(db)
    await cache.save_calendar([_row("CPI-24")], now=_SEP24)
    await cache.save_calendar([_row("CPI-25")], now=_SEP25)

    sep24 = await cache.list_calendar_snapshots(
        from_date=date(2026, 9, 24), to_date=date(2026, 9, 24)
    )
    assert len(sep24) == 1
    assert sep24[0].payload == [_row("CPI-24")]

    # The live last-good read has moved on, exactly as before the archive.
    record = await cache.load_calendar()
    assert record is not None
    assert record.payload == [_row("CPI-25")]


async def test_ensure_indexes_covers_archive_date_key() -> None:
    db = FakeDB()
    names = await NewsCache(db).ensure_indexes()
    assert "calendar_history_snapshot_date" in names
    assert "calendar_history_fetched_at" in names
    history_keys = db[CALENDAR_HISTORY_COLLECTION].indexes
    assert [("snapshot_date", 1)] in history_keys
    assert [("fetched_at", -1)] in history_keys
    news_keys = db[NEWS_CACHE_COLLECTION].indexes
    assert [("key", 1)] in news_keys
