"""Mongo-backed news/calendar cache (plan §6.1, §6.2).

Single collection ``news_cache`` keyed by entry ``key`` (calendar payload under
one fixed key, headline sets under per-query hashes). Freshness TTLs
(``CURRENTS_CACHE_MINUTES``, ``CALENDAR_MAX_AGE_HOURS``) are enforced in code
by the readers — deliberately **no** Mongo ``expireAfterSeconds`` index, so an
expired entry survives as the last-good copy that the stale/degraded paths
serve with a recorded ``asOf`` age (plan §6.1: restarts and offline periods
keep serving the last good copy).

Designed against :mod:`app.db.client`'s ``MongoDatabase`` handle (pass
``get_database(client, name)``); the ``db`` parameter is duck-typed
(``db[collection_name]`` → collection with async ``find_one``/``update_one``/
``create_index``) so tests can substitute an in-memory fake.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.timeutil import as_utc

logger = logging.getLogger(__name__)

NEWS_CACHE_COLLECTION = "news_cache"
CALENDAR_CACHE_KEY = "faireconomy:calendar:thisweek"

_KIND_CALENDAR = "calendar"
_KIND_HEADLINES = "headlines"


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

    async def ensure_indexes(self) -> list[str]:
        """Create the collection indexes; returns the created index names.

        Index needs for the wiring agent: unique ``key`` (one doc per cached
        entry) plus ``fetched_at`` for age-ordered reads. No TTL expiry index
        by design (see module docstring).
        """
        collection = self._collection()
        names: list[str] = []
        names.append(
            await collection.create_index([("key", 1)], unique=True, name="news_cache_key")
        )
        names.append(
            await collection.create_index([("fetched_at", -1)], name="news_cache_fetched_at")
        )
        return names

    async def save_calendar(self, payload: list[dict[str, Any]], *, now: datetime) -> None:
        """Upsert the raw calendar payload with its fetch time."""
        await self._collection().update_one(
            {"key": CALENDAR_CACHE_KEY},
            {
                "$set": {
                    "key": CALENDAR_CACHE_KEY,
                    "kind": _KIND_CALENDAR,
                    "fetched_at": _as_utc(now),
                    "payload": payload,
                }
            },
            upsert=True,
        )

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
    "NEWS_CACHE_COLLECTION",
    "CalendarCacheRecord",
    "HeadlineCacheRecord",
    "NewsCache",
    "calendar_is_fresh",
    "headline_cache_key",
    "headlines_are_fresh",
]
