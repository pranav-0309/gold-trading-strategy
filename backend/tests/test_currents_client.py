"""Currents client tests (plan §12 Currents row).

``httpx.MockTransport`` throughout — no test touches the network. The cache
layer runs against an in-memory fake collection (same ``db[name]`` surface as
``MongoDatabase``), mirroring the ``broker/fake.py`` pattern.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.news.cache import NewsCache, headline_cache_key
from app.news.currents import CurrentsClient, CurrentsConfig

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "currents_sample.json"


class FakeCollection:
    """In-memory stand-in for a Mongo collection (find_one/update_one/index)."""

    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}
        self.index_names: list[str] = []

    async def update_one(
        self, filt: dict[str, Any], update: dict[str, Any], upsert: bool = False
    ) -> None:
        key = filt["key"]
        doc = self.docs.get(key, {})
        doc.update(update.get("$set", {}))
        self.docs[key] = doc

    async def find_one(self, filt: dict[str, Any]) -> dict[str, Any] | None:
        return self.docs.get(filt["key"])

    async def create_index(self, keys: Any, **kwargs: Any) -> str:
        name = str(kwargs.get("name", f"idx_{len(self.index_names)}"))
        self.index_names.append(name)
        return name


def _fake_db() -> dict[str, FakeCollection]:
    from app.news.cache import NEWS_CACHE_COLLECTION

    return {NEWS_CACHE_COLLECTION: FakeCollection()}


def _fixture_body() -> dict[str, Any]:
    return json.loads(FIXTURE_PATH.read_text())


def _ok_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=_fixture_body())


def _make_client(
    handler: Any,
    *,
    db: dict[str, FakeCollection] | None = None,
    api_key: str | None = "test-key",
    **config_kwargs: Any,
) -> tuple[CurrentsClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    config = CurrentsConfig(api_key=api_key, **config_kwargs)
    cache = NewsCache(db) if db is not None else None
    return CurrentsClient(config, transport=httpx.MockTransport(wrapped), cache=cache), seen


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


async def test_fetch_success_parses_and_caches() -> None:
    db = _fake_db()
    client, seen = _make_client(_ok_handler, db=db)
    result = await client.fetch_headlines("gold price", now=_utc(2026, 9, 16, 12, 0))
    # Third fixture item has an empty title → skipped.
    assert [headline.title for headline in result.headlines] == [
        "Gold steadies near record on Fed cut expectations",
        "Dollar index eases ahead of FOMC decision",
    ]
    assert result.degraded is False
    assert result.from_cache is False
    assert result.as_of == _utc(2026, 9, 16, 12, 0)
    assert len(seen) == 1
    params = seen[0].url.params
    assert params["keywords"] == "gold price"
    assert params["language"] == "en"


async def test_cache_hit_makes_no_http() -> None:
    db = _fake_db()
    client, seen = _make_client(_ok_handler, db=db)
    now = _utc(2026, 9, 16, 12, 0)
    first = await client.fetch_headlines("gold price", now=now)
    second = await client.fetch_headlines("gold price", now=now)
    assert len(seen) == 1
    assert second.from_cache is True
    assert second.degraded is False
    assert [h.url for h in second.headlines] == [h.url for h in first.headlines]


async def test_ttl_expiry_triggers_refetch() -> None:
    db = _fake_db()
    client, seen = _make_client(_ok_handler, db=db)
    t0 = _utc(2026, 9, 16, 12, 0)
    await client.fetch_headlines("gold price", now=t0)
    await client.fetch_headlines("gold price", now=t0 + timedelta(minutes=61))
    assert len(seen) == 2


async def test_fresh_within_ttl_serves_cache() -> None:
    db = _fake_db()
    client, seen = _make_client(_ok_handler, db=db)
    t0 = _utc(2026, 9, 16, 12, 0)
    await client.fetch_headlines("gold price", now=t0)
    await client.fetch_headlines("gold price", now=t0 + timedelta(minutes=59))
    assert len(seen) == 1


async def test_rate_limit_spillover_serves_stale_cache() -> None:
    db = _fake_db()
    cache = NewsCache(db)
    stale_at = _utc(2026, 9, 16, 10, 0)
    stale_key = headline_cache_key("dollar index", language="en", page_size=20)
    await cache.save_headlines(
        stale_key,
        [
            {
                "title": "Stale dollar story",
                "description": "",
                "url": "https://example.com/news/stale",
                "published_at": None,
                "source_name": "",
            }
        ],
        now=stale_at,
    )
    client, seen = _make_client(_ok_handler, db=db, max_requests_per_minute=1)
    now = _utc(2026, 9, 16, 12, 0)
    first = await client.fetch_headlines("gold price", now=now)
    assert first.degraded is False
    second = await client.fetch_headlines("dollar index", now=now)
    assert len(seen) == 1  # spillover made no HTTP call
    assert second.degraded is True
    assert "rate-limited" in (second.degraded_reason or "")
    assert [h.title for h in second.headlines] == ["Stale dollar story"]
    assert second.from_cache is True


async def test_rate_limit_spillover_empty_without_cache() -> None:
    db = _fake_db()
    client, seen = _make_client(_ok_handler, db=db, max_requests_per_minute=1)
    now = _utc(2026, 9, 16, 12, 0)
    await client.fetch_headlines("gold price", now=now)
    result = await client.fetch_headlines("uncached query", now=now)
    assert len(seen) == 1
    assert result.degraded is True
    assert result.headlines == ()


async def test_key_absent_degraded_path_makes_no_http() -> None:
    db = _fake_db()
    client, seen = _make_client(_ok_handler, db=db, api_key=None)
    result = await client.fetch_headlines("gold price", now=_utc(2026, 9, 16, 12, 0))
    assert len(seen) == 0
    assert result.degraded is True
    assert "key-absent" in (result.degraded_reason or "")
    assert result.headlines == ()


async def test_key_absent_serves_fresh_cache_degraded() -> None:
    db = _fake_db()
    live, _ = _make_client(_ok_handler, db=db, api_key="test-key")
    now = _utc(2026, 9, 16, 12, 0)
    await live.fetch_headlines("gold price", now=now)
    nokey, seen = _make_client(_ok_handler, db=db, api_key=None)
    result = await nokey.fetch_headlines("gold price", now=now)
    assert len(seen) == 0
    assert result.degraded is True
    assert result.from_cache is True
    assert len(result.headlines) == 2


async def test_transport_error_serves_stale_cache() -> None:
    db = _fake_db()
    cache = NewsCache(db)
    stale_at = _utc(2026, 9, 16, 9, 0)
    key = headline_cache_key("gold price", language="en", page_size=20)
    await cache.save_headlines(
        key,
        [
            {
                "title": "Stale gold story",
                "description": "",
                "url": "https://example.com/news/stale-gold",
                "published_at": None,
                "source_name": "",
            }
        ],
        now=stale_at,
    )

    def failing(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns down")

    client, seen = _make_client(failing, db=db)
    result = await client.fetch_headlines("gold price", now=_utc(2026, 9, 16, 12, 0))
    assert len(seen) == 1
    assert result.degraded is True
    assert "unreachable" in (result.degraded_reason or "")
    assert [h.title for h in result.headlines] == ["Stale gold story"]


async def test_http_500_without_cache_gives_empty_degraded() -> None:
    def server_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    client, _ = _make_client(server_error, db=_fake_db())
    result = await client.fetch_headlines("gold price", now=_utc(2026, 9, 16, 12, 0))
    assert result.degraded is True
    assert "currents-http-500" in (result.degraded_reason or "")
    assert result.headlines == ()


async def test_bad_payload_missing_news_array() -> None:
    def bad(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "ok"})

    client, _ = _make_client(bad, db=_fake_db())
    result = await client.fetch_headlines("gold price", now=_utc(2026, 9, 16, 12, 0))
    assert result.degraded is True
    assert "bad-payload" in (result.degraded_reason or "")


async def test_request_params_match_plan() -> None:
    db = _fake_db()
    client, seen = _make_client(_ok_handler, db=db)
    await client.fetch_headlines("gold price", now=_utc(2026, 9, 16, 12, 0))
    params = seen[0].url.params
    assert params["pageSize"] == "20"
    assert params["sortBy"] == "published_desc"
    assert params["apiKey"] == "test-key"


async def test_fetch_all_merges_and_dedupes() -> None:
    db = _fake_db()
    client, seen = _make_client(_ok_handler, db=db)
    result = await client.fetch_all(["gold price", "dollar index"], now=_utc(2026, 9, 16, 12, 0))
    assert result.degraded is False
    assert len(seen) == 2
    # Same fixture served for both queries → same 2 URLs → deduped to 2.
    assert len(result.headlines) == 2


async def test_fetch_all_partial_failure_degrades() -> None:
    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("keywords") == "bad query":
            return httpx.Response(500, text="boom")
        return httpx.Response(200, json=_fixture_body())

    db = _fake_db()
    client, _ = _make_client(flaky, db=db)
    result = await client.fetch_all(["gold price", "bad query"], now=_utc(2026, 9, 16, 12, 0))
    assert result.degraded is True
    assert result.degraded_reason is not None and "bad query" in result.degraded_reason
    assert len(result.headlines) == 2  # good query's headlines still served


async def test_cache_roundtrip_via_news_cache() -> None:
    db = _fake_db()
    cache = NewsCache(db)
    assert await cache.ensure_indexes() == ["news_cache_key", "news_cache_fetched_at"]
    now = _utc(2026, 9, 16, 12, 0)
    key = headline_cache_key("gold price")
    assert await cache.load_headlines(key) is None
    await cache.save_headlines(key, [{"title": "t"}], now=now)
    record = await cache.load_headlines(key)
    assert record is not None
    assert record.headlines == [{"title": "t"}]
    assert record.fetched_at == now


async def test_calendar_cache_roundtrip_via_news_cache() -> None:
    from app.news.cache import CALENDAR_CACHE_KEY

    db = _fake_db()
    cache = NewsCache(db)
    assert await cache.load_calendar() is None
    now = _utc(2026, 9, 16, 12, 0)
    await cache.save_calendar([{"title": "NFP"}], now=now)
    record = await cache.load_calendar()
    assert record is not None
    assert record.payload == [{"title": "NFP"}]
    assert record.fetched_at == now
    assert CALENDAR_CACHE_KEY == "faireconomy:calendar:thisweek"


def test_headline_cache_key_stable_and_scoped() -> None:
    assert headline_cache_key("gold price") == headline_cache_key(" Gold Price ")
    assert headline_cache_key("gold price") != headline_cache_key("dollar index")
    assert headline_cache_key("gold price") != headline_cache_key("gold price", page_size=10)


def test_config_defaults_match_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CURRENTS_API_KEY", raising=False)
    monkeypatch.delenv("CURRENTS_CACHE_MINUTES", raising=False)
    config = CurrentsConfig.from_env()
    assert config.api_key is None
    assert config.cache_minutes == 60
    assert config.page_size == 20
    assert config.language == "en"
    assert config.max_requests_per_minute == 5


def test_config_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CURRENTS_API_KEY", "live-key")
    monkeypatch.setenv("CURRENTS_CACHE_MINUTES", "15")
    config = CurrentsConfig.from_env()
    assert config.api_key == "live-key"
    assert config.cache_minutes == 15


def test_config_blank_key_means_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CURRENTS_API_KEY", "   ")
    assert CurrentsConfig.from_env().api_key is None
