"""Exa MCP executor tests (plan §9, step 1; §5 A3).

``httpx.MockTransport`` throughout — no test touches the network. Covers:
happy search, key-absent, rate-limit, HTTP 500, bad payload, ``agent_run``
blocklist, fetch URL cap, search caching, and the allowlist grep-guard.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.llm.tools import (
    ALLOWLIST,
    CALC_TOOL_NAME,
    FORECAST_TOOL_SPECS,
    MACRO_TOOL_SPECS,
    WEB_FETCH_TOOL_NAME,
    WEB_SEARCH_ADVANCED_TOOL_NAME,
    WEB_SEARCH_TOOL_NAME,
)
from app.news.cache import NEWS_CACHE_COLLECTION, NewsCache
from app.news.exa_tools import ExaMCPToolExecutor, ExaToolConfig
from app.news.keywords import EXA_INCLUDE_DOMAINS


class FakeCollection:
    """In-memory stand-in for a Mongo collection (find_one/update_one)."""

    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}

    async def update_one(
        self, filt: dict[str, Any], update: dict[str, Any], upsert: bool = False
    ) -> None:
        key = filt["key"]
        doc = self.docs.get(key, {})
        doc.update(update.get("$set", {}))
        self.docs[key] = doc

    async def find_one(self, filt: dict[str, Any]) -> dict[str, Any] | None:
        return self.docs.get(filt["key"])


def _search_result(items: list[dict[str, str]]) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps({"results": items})}]}


def _fetch_result(body: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps({"content": body})}]}


def _mcp_response(payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": payload})


def _make_executor(
    handler: Any,
    *,
    api_key: str | None = "test-key",
    cache: NewsCache | None = None,
    **config_kwargs: Any,
) -> tuple[ExaMCPToolExecutor, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    config = ExaToolConfig(api_key=api_key, **config_kwargs)
    return (
        ExaMCPToolExecutor(config, transport=httpx.MockTransport(wrapped), cache=cache),
        seen,
    )


def _ok_search_handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content.decode("utf-8"))
    name = body["params"]["name"]
    if name == WEB_FETCH_TOOL_NAME:
        url = body["params"]["arguments"]["url"]
        return _mcp_response(_fetch_result(f"Article body for {url}. " * 200))
    return _mcp_response(
        _search_result(
            [
                {
                    "title": "Gold steadies on Fed expectations",
                    "url": "https://reuters.com/gold-1",
                    "text": "Gold held near records as rate-cut bets grew.",
                },
                {
                    "title": "Dollar slips ahead of data",
                    "url": "https://bloomberg.com/dollar-1",
                    "text": "The dollar index eased before Friday figures.",
                },
            ]
        )
    )


async def test_search_happy_path_formats_and_sends_key() -> None:
    executor, seen = _make_executor(_ok_search_handler)
    result = await executor.execute(WEB_SEARCH_TOOL_NAME, {"query": "gold price Fed"})
    assert "Gold steadies on Fed expectations" in result
    assert "https://reuters.com/gold-1" in result
    assert len(seen) == 1
    assert seen[0].headers["x-api-key"] == "test-key"
    body = json.loads(seen[0].content.decode("utf-8"))
    assert body["method"] == "tools/call"
    assert body["params"]["name"] == WEB_SEARCH_TOOL_NAME


async def test_advanced_search_pins_domains_and_freshness() -> None:
    executor, seen = _make_executor(_ok_search_handler)
    result = await executor.execute(
        WEB_SEARCH_ADVANCED_TOOL_NAME, {"query": "XAU/USD outlook"}
    )
    assert "Gold steadies" in result
    sent_args = json.loads(seen[0].content.decode("utf-8"))["params"]["arguments"]
    assert sent_args["includeDomains"] == list(EXA_INCLUDE_DOMAINS)
    assert sent_args["maxAgeHours"] == 48


async def test_key_absent_makes_no_http() -> None:
    executor, seen = _make_executor(_ok_search_handler, api_key=None)
    result = await executor.execute(WEB_SEARCH_TOOL_NAME, {"query": "gold"})
    assert result.startswith("error: exa-key-absent")
    assert seen == []


async def test_rate_limit_after_five_calls() -> None:
    executor, seen = _make_executor(_ok_search_handler)
    for i in range(5):
        result = await executor.execute(WEB_SEARCH_TOOL_NAME, {"query": f"gold {i}"})
        assert not result.startswith("error:")
    limited = await executor.execute(WEB_SEARCH_TOOL_NAME, {"query": "gold 5"})
    assert limited == "error: exa-rate-limited"
    assert len(seen) == 5


async def test_http_500_becomes_error_string() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    executor, _ = _make_executor(handler)
    result = await executor.execute(WEB_SEARCH_TOOL_NAME, {"query": "gold"})
    assert result == "error: exa-http-500"


async def test_bad_payload_becomes_error_string() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not json at all")

    executor, _ = _make_executor(handler)
    result = await executor.execute(WEB_SEARCH_TOOL_NAME, {"query": "gold"})
    assert result == "error: exa-bad-payload"


async def test_agent_run_is_blocked_without_http() -> None:
    executor, seen = _make_executor(_ok_search_handler)
    assert (await executor.execute("agent_run", {})).startswith("error: tool-not-allowed")
    assert (await executor.execute("web_scrape_exa", {})).startswith(
        "error: tool-not-allowed"
    )
    assert seen == []


async def test_fetch_cap_rejects_four_urls() -> None:
    executor, seen = _make_executor(_ok_search_handler)
    urls = [f"https://example.invalid/{i}" for i in range(4)]
    assert await executor.execute(WEB_FETCH_TOOL_NAME, {"urls": urls}) == (
        "error: invalid-args"
    )
    assert seen == []


async def test_fetch_happy_path_caps_body() -> None:
    executor, _ = _make_executor(_ok_search_handler)
    urls = ["https://reuters.com/gold-1", "https://bloomberg.com/dollar-1"]
    result = await executor.execute(WEB_FETCH_TOOL_NAME, {"urls": urls})
    for url in urls:
        assert url in result
    # ~3000 chars per URL body plus the "## url" headers.
    assert len(result) <= 2 * 3000 + sum(len(url) + 5 for url in urls)


async def test_search_caches_second_call() -> None:
    db = {NEWS_CACHE_COLLECTION: FakeCollection()}
    executor, seen = _make_executor(_ok_search_handler, cache=NewsCache(db))
    first = await executor.execute(WEB_SEARCH_TOOL_NAME, {"query": "gold price Fed"})
    second = await executor.execute(WEB_SEARCH_TOOL_NAME, {"query": "gold price Fed"})
    assert len(seen) == 1
    assert second.startswith("[cached]")
    assert "Gold steadies on Fed expectations" in second
    assert "Gold steadies on Fed expectations" in first


async def test_sse_framed_response_parses_results() -> None:
    payload = _search_result(
        [
            {
                "title": "Gold steadies on Fed expectations",
                "url": "https://reuters.com/gold-1",
                "text": "Gold held near records as rate-cut bets grew.",
            }
        ]
    )
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": payload})
    sse_text = f"data: {body}\n\ndata: [DONE]\n\n"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=sse_text,
        )

    executor, seen = _make_executor(handler)
    result = await executor.execute(WEB_SEARCH_TOOL_NAME, {"query": "gold price Fed"})
    assert "Gold steadies on Fed expectations" in result
    assert "https://reuters.com/gold-1" in result
    assert len(seen) == 1


def test_allowlist_is_exactly_the_four_tools() -> None:
    """Grep-guard companion: ``agent_run`` is never a callable tool (plan §9.2)."""
    assert (
        frozenset(
            {
                WEB_SEARCH_TOOL_NAME,
                WEB_SEARCH_ADVANCED_TOOL_NAME,
                WEB_FETCH_TOOL_NAME,
                CALC_TOOL_NAME,
            }
        )
        == ALLOWLIST
    )
    assert "agent_run" not in ALLOWLIST
    macro_names = {spec["function"]["name"] for spec in MACRO_TOOL_SPECS}
    forecast_names = {spec["function"]["name"] for spec in FORECAST_TOOL_SPECS}
    assert macro_names | forecast_names == ALLOWLIST
    assert "agent_run" not in macro_names | forecast_names
