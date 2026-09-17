"""Currents API headlines client with cache + rate-limit (plan §6.2).

``httpx`` against the Currents ``search`` endpoint (``language=en``,
``pageSize`` capped, ``sortBy=published_desc``; API key sent as the documented
``apiKey`` query parameter). The only HTTP-touching news module alongside
``llm/client.py`` (plan §4 hard rules).

Failure semantics: fetch-time problems (missing key, rate-limit spillover,
transport/HTTP errors, bad payloads) never raise — they return a degraded
:class:`NewsResult` serving the cached-or-empty headlines with a named
``degraded_reason`` and the ``newsDegraded``-equivalent ``degraded`` flag.
Empty headlines never block the pipeline; the Macro agent reports "no fresh
headlines" and the Trader proceeds on technicals + forecast only.
"""

from __future__ import annotations

import logging
import os
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from app.timeutil import as_utc

if TYPE_CHECKING:
    from app.settings import Settings

from app.news.cache import (
    NewsCache,
    headline_cache_key,
    headlines_are_fresh,
)
from app.news.keywords import CURRENTS_PAGE_SIZE_DEFAULT, CURRENTS_QUERIES

logger = logging.getLogger(__name__)

DEFAULT_CURRENTS_BASE_URL = "https://api.currentsapi.services/v1/search"


def _env_int(name: str, default: int) -> int:
    """Strict int parsing: ``"60.9"`` is rejected (no silent truncation)."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class CurrentsConfig:
    """Per-module Currents config holding the plan §11 defaults.

    Reads env overrides via :meth:`from_env`. A later wiring agent will move
    these fields into ``Settings``; until then every consumer builds config here.
    """

    api_key: str | None = None
    base_url: str = DEFAULT_CURRENTS_BASE_URL
    cache_minutes: int = 60
    page_size: int = CURRENTS_PAGE_SIZE_DEFAULT
    language: str = "en"
    max_requests_per_minute: int = 5
    timeout_s: float = 20.0

    @classmethod
    def from_env(cls) -> CurrentsConfig:
        """Build config from the environment, falling back to plan defaults."""
        raw_key = os.environ.get("CURRENTS_API_KEY", "")
        return cls(
            api_key=raw_key.strip() or None,
            cache_minutes=_env_int("CURRENTS_CACHE_MINUTES", 60),
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> CurrentsConfig:
        """Build from ``Settings`` (single source of truth, I4)."""
        key = (settings.currents_api_key or "").strip() or None
        return cls(api_key=key, cache_minutes=settings.currents_cache_minutes)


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


class CurrentsError(Exception):
    """Named live-fetch failure (transport, HTTP status, or bad payload)."""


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


def _parse_item(item: Any) -> Headline | None:
    if not isinstance(item, dict):
        return None
    title = item.get("title")
    url = item.get("url")
    if not isinstance(title, str) or not title.strip():
        return None
    if not isinstance(url, str) or not url.strip():
        return None
    description = item.get("description", "")
    source = item.get("source_name", item.get("source", ""))
    if isinstance(source, dict):
        source = source.get("name", "")
    published = item.get("published_at", item.get("publishedAt", item.get("published")))
    return Headline(
        title=title.strip(),
        description=description if isinstance(description, str) else "",
        url=url.strip(),
        published_at=_parse_time(published),
        source_name=source if isinstance(source, str) else "",
    )


class _RateLimiter:
    """In-process token bucket: at most ``max_calls`` live calls per window.

    Scope note (minor 7): the bucket lives on the client instance, which the
    pipeline constructs per run — so the 5/min cap bounds single-run bursts
    (4 sequential queries), not cross-run throughput. Cross-run limiting
    would need a process-wide bucket; v1 deliberately keeps per-run scope.
    """

    def __init__(self, max_calls: int, per_seconds: float = 60.0) -> None:
        self._max_calls = max(1, max_calls)
        self._per_seconds = per_seconds
        self._hits: deque[float] = deque()

    def allow(self) -> bool:
        """Consume one budget unit; False when the bucket is empty (no HTTP)."""
        now = time.monotonic()
        while self._hits and now - self._hits[0] >= self._per_seconds:
            self._hits.popleft()
        if len(self._hits) >= self._max_calls:
            return False
        self._hits.append(now)
        return True


class CurrentsClient:
    """Headlines fetcher: cache-first, rate-limited, degrade-never-raise.

    ``transport`` is an ``httpx`` transport (tests pass ``MockTransport`` —
    no test touches the network). ``cache`` is a :class:`NewsCache` over any
    db handle (real ``MongoDatabase`` or an in-memory fake); ``None`` means
    live-or-empty with no caching.
    """

    def __init__(
        self,
        config: CurrentsConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        cache: NewsCache | None = None,
    ) -> None:
        self._config = config
        self._transport = transport
        self._cache = cache
        self._limiter = _RateLimiter(config.max_requests_per_minute)

    def _degraded(self, record: Any, reason: str) -> NewsResult:
        headlines = _record_headlines(record)
        return NewsResult(
            headlines=headlines,
            degraded=True,
            degraded_reason=reason,
            from_cache=record is not None,
            as_of=record.fetched_at if record is not None else None,
        )

    async def _load_record(self, key: str) -> Any | None:
        if self._cache is None:
            return None
        try:
            return await self._cache.load_headlines(key)
        except Exception as exc:  # noqa: BLE001 — cache must never fail a fetch
            logger.warning("currents: cache read failed for %s: %s", key, exc)
            return None

    async def _fetch_live(self, query: str) -> list[Headline]:
        params: dict[str, str | int] = {
            "keywords": query,
            "language": self._config.language,
            "pageSize": self._config.page_size,
            "sortBy": "published_desc",
            "apiKey": self._config.api_key or "",
        }
        try:
            async with httpx.AsyncClient(transport=self._transport) as client:
                response = await client.get(
                    self._config.base_url, params=params, timeout=self._config.timeout_s
                )
        except httpx.HTTPError as exc:
            # S1: persist the error code only; the full text stays server-side.
            logger.warning("currents: live fetch unreachable", extra={"error": str(exc)})
            raise CurrentsError("currents-unreachable") from exc
        if response.status_code != 200:
            logger.warning(
                "currents: live fetch HTTP error",
                extra={"status": response.status_code, "body": response.text[:200]},
            )
            raise CurrentsError(f"currents-http-{response.status_code}")
        try:
            body = response.json()
        except ValueError as exc:
            raise CurrentsError(f"currents-bad-payload: invalid JSON: {exc}") from exc
        news = body.get("news") if isinstance(body, dict) else None
        if not isinstance(news, list):
            raise CurrentsError("currents-bad-payload: missing 'news' array")
        headlines: list[Headline] = []
        for item in news:
            headline = _parse_item(item)
            if headline is not None:
                headlines.append(headline)
        return headlines

    async def fetch_headlines(self, query: str, *, now: datetime | None = None) -> NewsResult:
        """Fetch one query's headlines: fresh cache → live → stale/empty."""
        now_utc = now if now is not None else datetime.now(UTC)
        key = headline_cache_key(
            query, language=self._config.language, page_size=self._config.page_size
        )
        record = await self._load_record(key)
        if record is not None and headlines_are_fresh(
            record, max_age_minutes=self._config.cache_minutes, now=now_utc
        ):
            if self._config.api_key is None:
                return NewsResult(
                    headlines=_record_headlines(record),
                    degraded=True,
                    degraded_reason="currents-key-absent: serving fresh cache",
                    from_cache=True,
                    as_of=record.fetched_at,
                )
            return NewsResult(
                headlines=_record_headlines(record),
                degraded=False,
                degraded_reason=None,
                from_cache=True,
                as_of=record.fetched_at,
            )
        if self._config.api_key is None:
            return self._degraded(record, "currents-key-absent: CURRENTS_API_KEY is not set")
        if not self._limiter.allow():
            return self._degraded(record, "currents-rate-limited: serving cache-or-empty")
        try:
            headlines = await self._fetch_live(query)
        except CurrentsError as exc:
            return self._degraded(record, str(exc))
        if self._cache is not None:
            try:
                await self._cache.save_headlines(
                    key, [headline.to_doc() for headline in headlines], now=now_utc
                )
            except Exception as exc:  # noqa: BLE001 — headlines beat cache errors
                logger.warning("currents: cache save failed for %s: %s", key, exc)
        return NewsResult(
            headlines=tuple(headlines),
            degraded=False,
            degraded_reason=None,
            from_cache=False,
            as_of=now_utc,
        )

    async def fetch_all(
        self,
        queries: Sequence[str] = CURRENTS_QUERIES,
        *,
        now: datetime | None = None,
    ) -> NewsResult:
        """Fetch the whole query set, merged and de-duplicated by URL.

        Degraded when any query degrades; empty headlines never block — the
        caller reports "no fresh headlines" and proceeds without them.
        """
        now_utc = now if now is not None else datetime.now(UTC)
        merged: list[Headline] = []
        seen_urls: set[str] = set()
        reasons: list[str] = []
        from_cache_all = True
        oldest_as_of: datetime | None = None
        for query in queries:
            result = await self.fetch_headlines(query, now=now_utc)
            if result.degraded and result.degraded_reason:
                reasons.append(f"{query}: {result.degraded_reason}")
            from_cache_all = from_cache_all and result.from_cache
            if result.as_of is not None and (oldest_as_of is None or result.as_of < oldest_as_of):
                oldest_as_of = result.as_of
            for headline in result.headlines:
                if headline.url not in seen_urls:
                    seen_urls.add(headline.url)
                    merged.append(headline)
        degraded = bool(reasons)
        return NewsResult(
            headlines=tuple(merged),
            degraded=degraded,
            degraded_reason="; ".join(reasons) if degraded else None,
            from_cache=from_cache_all,
            as_of=oldest_as_of,
        )


def _record_headlines(record: Any | None) -> tuple[Headline, ...]:
    if record is None:
        return ()
    headlines: list[Headline] = []
    for doc in record.headlines:
        headline = Headline.from_doc(doc)
        if headline is not None:
            headlines.append(headline)
    return tuple(headlines)


__all__ = [
    "CurrentsClient",
    "CurrentsConfig",
    "CurrentsError",
    "DEFAULT_CURRENTS_BASE_URL",
    "Headline",
    "NewsResult",
]
