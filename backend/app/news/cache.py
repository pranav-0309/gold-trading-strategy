"""Mongo-backed news/calendar cache (plan §6.1, §6.2).

Single collection ``news_cache`` keyed by entry ``key`` (calendar payload under
one fixed key, headline sets under per-query hashes). Freshness TTLs
(``CALENDAR_MAX_AGE_HOURS``) are enforced in code by the readers — deliberately
**no** Mongo ``expireAfterSeconds`` index, so an expired entry survives as the
last-good copy that the stale/degraded paths serve with a recorded ``asOf`` age
(plan §6.1: restarts and offline periods keep serving the last good copy).

Designed against :mod:`app.db.client`'s ``MongoDatabase`` handle (pass
``get_database(client, name)``); the ``db`` parameter is duck-typed
(``db[collection_name]`` → collection with async ``find_one``/``update_one``/
``create_index``) so tests can substitute an in-memory fake.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from app.timeutil import as_utc

logger = logging.getLogger(__name__)

NEWS_CACHE_COLLECTION = "news_cache"
CALENDAR_CACHE_KEY = "faireconomy:calendar:thisweek"
#: Audit-only archive of dated calendar snapshots. Deliberately separate from
#: ``news_cache`` so the last-good upsert that the live readers depend on keeps
#: its single fixed-key document (one overwritten row) while the archive keeps
#: one row per UTC fetch day (post-mortem §7.3: prove what the calendar said at
#: trade time even after a later fetch overwrote it).
CALENDAR_HISTORY_COLLECTION = "calendar_history"

_KIND_CALENDAR = "calendar"
_KIND_CALENDAR_SNAPSHOT = "calendar_snapshot"
_KIND_HEADLINES = "headlines"


@dataclass(frozen=True, slots=True)
class Headline:
    """One parsed news headline."""

    title: str
    description: str
    url: str
    published_at: datetime | None
    source_name: str

    def to_doc(self) -> dict[str, Any]:
        """Serialise for the headlines cache (plain JSON-compatible dict)."""
        return {
            "title": self.title,
            "description": self.description,
            "url": self.url,
            "published_at": self.published_at.isoformat() if self.published_at else None,
            "source_name": self.source_name,
        }

    @classmethod
    def from_doc(cls, doc: Any) -> Headline | None:
        """Deserialise a cached doc; None when the row is malformed."""
        if not isinstance(doc, dict):
            return None
        title = doc.get("title")
        url = doc.get("url")
        if not isinstance(title, str) or not title.strip():
            return None
        if not isinstance(url, str) or not url.strip():
            return None
        description = doc.get("description", "")
        source_name = doc.get("source_name", "")
        return cls(
            title=title.strip(),
            description=description if isinstance(description, str) else "",
            url=url.strip(),
            published_at=_parse_time(doc.get("published_at")),
            source_name=source_name if isinstance(source_name, str) else "",
        )


@dataclass(frozen=True, slots=True)
class NewsResult:
    """Headline fetch outcome: headlines plus the degraded-cache path flags."""

    headlines: tuple[Headline, ...]
    degraded: bool
    degraded_reason: str | None
    from_cache: bool
    as_of: datetime | None


def _parse_time(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return as_utc(raw)
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S %z")
        except ValueError:
            return None
    return as_utc(parsed)


def headline_cache_key(query: str, *, language: str = "en", page_size: int = 20) -> str:
    """Stable per-query cache key (sha256 of normalised query parameters)."""
    normalized = f"{language.strip().lower()}|{page_size}|{query.strip().lower()}"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32]
    return f"currents:headlines:{digest}"


def _as_utc(ts: datetime) -> datetime:
    """Local alias over :func:`app.timeutil.as_utc` (single UTC policy)."""
    # PyMongo returns naive UTC datetimes; treat naive as UTC everywhere.
    return as_utc(ts)


@dataclass(frozen=True, slots=True)
class CalendarCacheRecord:
    """Last-good raw calendar payload plus its fetch time."""

    payload: list[dict[str, Any]]
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class HeadlineCacheRecord:
    """Last-good headline docs for one query plus their fetch time."""

    headlines: list[dict[str, Any]]
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class CalendarSnapshotRecord:
    """One dated audit snapshot of a raw calendar payload (post-mortem §7.3).

    Distinct from :class:`CalendarCacheRecord` (the single last-good row the live
    readers serve): the archive keeps one row per UTC fetch day, so a later
    weekly fetch cannot erase what the calendar said on an earlier trade day.
    """

    snapshot_date: date
    payload: list[dict[str, Any]]
    fetched_at: datetime


def calendar_snapshot_key(snapshot_date: date) -> str:
    """Stable archive key for one UTC fetch day (upsert target, one row/day)."""
    return f"{CALENDAR_CACHE_KEY}:{snapshot_date.isoformat()}"


def _parse_date(raw: Any) -> date | None:
    """Parse a stored ``snapshot_date``; None when malformed (skip, never raise)."""
    if isinstance(raw, datetime):
        return as_utc(raw).date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return date.fromisoformat(raw.strip())
        except ValueError:
            return None
    return None


def calendar_is_fresh(
    record: CalendarCacheRecord | None, *, max_age_hours: float, now: datetime
) -> bool:
    """True when a calendar record exists and is younger than ``max_age_hours``."""
    if record is None:
        return False
    age_s = (_as_utc(now) - _as_utc(record.fetched_at)).total_seconds()
    return max(0.0, age_s) <= max_age_hours * 3600.0


def headlines_are_fresh(
    record: HeadlineCacheRecord | None, *, max_age_minutes: float, now: datetime
) -> bool:
    """True when a headline record exists and is younger than ``max_age_minutes``."""
    if record is None:
        return False
    age_s = (_as_utc(now) - _as_utc(record.fetched_at)).total_seconds()
    return max(0.0, age_s) <= max_age_minutes * 60.0


class NewsCache:
    """Thin async wrapper over the ``news_cache`` collection.

    ``db`` is the ``MongoDatabase`` handle from :mod:`app.db.client` (or an
    in-memory fake exposing the same ``db[name]`` collection surface).
    """

    def __init__(self, db: Any) -> None:
        self._db = db

    def _collection(self) -> Any:
        return self._db[NEWS_CACHE_COLLECTION]

    def _history_collection(self) -> Any:
        return self._db[CALENDAR_HISTORY_COLLECTION]

    async def ensure_indexes(self) -> list[str]:
        """Create the collection indexes; returns the created index names.

        Index needs for the wiring agent: unique ``key`` (one doc per cached
        entry) plus ``fetched_at`` for age-ordered reads. No TTL expiry index
        by design (see module docstring). The audit archive additionally gets a
        unique ``snapshot_date`` key so a same-day refetch replaces that day's
        row instead of multiplying it.
        """
        collection = self._collection()
        names: list[str] = []
        names.append(
            await collection.create_index([("key", 1)], unique=True, name="news_cache_key")
        )
        names.append(
            await collection.create_index([("fetched_at", -1)], name="news_cache_fetched_at")
        )
        names.append(
            await self._history_collection().create_index(
                [("snapshot_date", 1)], unique=True, name="calendar_history_snapshot_date"
            )
        )
        names.append(
            await self._history_collection().create_index(
                [("fetched_at", -1)], name="calendar_history_fetched_at"
            )
        )
        return names

    async def save_calendar(self, payload: list[dict[str, Any]], *, now: datetime) -> None:
        """Upsert the raw calendar payload with its fetch time.

        Also writes one dated audit row to ``calendar_history`` keyed by the UTC
        fetch day. That archive write is best-effort: a failure there is logged
        and swallowed so it can never break the live last-good write (post-mortem
        §7.3). The last-good upsert keeps its fixed key and semantics.
        """
        fetched_at = _as_utc(now)
        await self._collection().update_one(
            {"key": CALENDAR_CACHE_KEY},
            {
                "$set": {
                    "key": CALENDAR_CACHE_KEY,
                    "kind": _KIND_CALENDAR,
                    "fetched_at": fetched_at,
                    "payload": payload,
                }
            },
            upsert=True,
        )
        snapshot_date = fetched_at.date()
        try:
            await self._history_collection().update_one(
                {"key": calendar_snapshot_key(snapshot_date)},
                {
                    "$set": {
                        "key": calendar_snapshot_key(snapshot_date),
                        "kind": _KIND_CALENDAR_SNAPSHOT,
                        "snapshot_date": snapshot_date.isoformat(),
                        "fetched_at": fetched_at,
                        "payload": payload,
                    }
                },
                upsert=True,
            )
        except Exception:
            logger.warning(
                "news_cache: calendar archive write failed (last-good write kept)",
                exc_info=True,
            )

    async def list_calendar_snapshots(
        self,
        *,
        from_date: date | None = None,
        to_date: date | None = None,
        limit: int = 60,
    ) -> list[CalendarSnapshotRecord]:
        """Return dated calendar archive rows, oldest first (audit read).

        ``from_date``/``to_date`` are inclusive UTC days; ``limit`` caps the
        rows returned. Malformed rows are skipped and any read failure logs and
        yields ``[]`` — this path never raises. It is audit-only and does not
        participate in the live last-good read (see :meth:`load_calendar`).
        """
        query: dict[str, Any] = {}
        window: dict[str, Any] = {}
        if from_date is not None:
            window["$gte"] = from_date.isoformat()
        if to_date is not None:
            window["$lte"] = to_date.isoformat()
        if window:
            query["snapshot_date"] = window
        capped = max(1, limit)
        try:
            cursor = self._history_collection().find(query).sort("snapshot_date", 1).limit(capped)
            docs = await cursor.to_list(length=capped)
        except Exception:
            logger.warning("news_cache: calendar archive read failed", exc_info=True)
            return []
        records: list[CalendarSnapshotRecord] = []
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            snapshot_date = _parse_date(doc.get("snapshot_date"))
            payload = doc.get("payload")
            fetched_at = doc.get("fetched_at")
            if (
                snapshot_date is None
                or not isinstance(payload, list)
                or not isinstance(fetched_at, datetime)
            ):
                logger.warning("news_cache: skipping malformed calendar snapshot row")
                continue
            records.append(
                CalendarSnapshotRecord(
                    snapshot_date=snapshot_date,
                    payload=[row for row in payload if isinstance(row, dict)],
                    fetched_at=_as_utc(fetched_at),
                )
            )
        return records

    async def load_calendar(self) -> CalendarCacheRecord | None:
        """Return the last-good calendar record, or None when never cached."""
        doc = await self._collection().find_one({"key": CALENDAR_CACHE_KEY})
        if not isinstance(doc, dict):
            return None
        payload = doc.get("payload", [])
        fetched_at = doc.get("fetched_at")
        if not isinstance(payload, list) or not isinstance(fetched_at, datetime):
            logger.warning("news_cache: ignoring malformed calendar entry")
            return None
        return CalendarCacheRecord(
            payload=[row for row in payload if isinstance(row, dict)],
            fetched_at=_as_utc(fetched_at),
        )

    async def save_headlines(
        self, key: str, headlines: list[dict[str, Any]], *, now: datetime
    ) -> None:
        """Upsert one query's headline docs with their fetch time."""
        await self._collection().update_one(
            {"key": key},
            {
                "$set": {
                    "key": key,
                    "kind": _KIND_HEADLINES,
                    "fetched_at": _as_utc(now),
                    "payload": headlines,
                }
            },
            upsert=True,
        )

    async def load_headlines(self, key: str) -> HeadlineCacheRecord | None:
        """Return the last-good headline record for ``key``, or None."""
        doc = await self._collection().find_one({"key": key})
        if not isinstance(doc, dict):
            return None
        payload = doc.get("payload", [])
        fetched_at = doc.get("fetched_at")
        if not isinstance(payload, list) or not isinstance(fetched_at, datetime):
            logger.warning("news_cache: ignoring malformed headlines entry for %s", key)
            return None
        return HeadlineCacheRecord(
            headlines=[row for row in payload if isinstance(row, dict)],
            fetched_at=_as_utc(fetched_at),
        )


__all__ = [
    "CALENDAR_CACHE_KEY",
    "CALENDAR_HISTORY_COLLECTION",
    "NEWS_CACHE_COLLECTION",
    "CalendarCacheRecord",
    "CalendarSnapshotRecord",
    "Headline",
    "HeadlineCacheRecord",
    "NewsCache",
    "NewsResult",
    "calendar_is_fresh",
    "calendar_snapshot_key",
    "headline_cache_key",
    "headlines_are_fresh",
]
