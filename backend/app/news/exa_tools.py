"""Exa MCP search/fetch tool executor for the Macro agent (plan §5 A3).

``ExaMCPToolExecutor`` speaks MCP Streamable-HTTP to ``EXA_MCP_URL`` with the
``x-api-key`` header, calling only the 3 allowed MCP tools
(``web_search_exa``, ``web_search_advanced_exa``, ``web_fetch_exa``).

Failure semantics: every failure (missing key, rate-limit spillover,
transport/HTTP errors, bad payloads, empty results) returns an ``"error: ..."``
string so the model degrades gracefully in-loop — ``execute`` never raises.
Search results reuse :class:`NewsCache` under an ``exa:`` key prefix; fetch
bodies are always live (never cached).

NOTE: ``agent_run`` is intentionally never registered or forwarded. The only
place that literal may appear in this module is the blocklist branch below
(grep-audited per plan §9).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from app.llm.tools import ToolExecutor
from app.news.cache import NewsCache, headlines_are_fresh
from app.news.keywords import EXA_INCLUDE_DOMAINS

if TYPE_CHECKING:
    from app.settings import Settings

logger = logging.getLogger(__name__)

DEFAULT_EXA_MCP_URL = (
    "https://mcp.exa.ai/mcp?tools=web_search_exa,web_fetch_exa,web_search_advanced_exa"
)

WEB_SEARCH_TOOL = "web_search_exa"
WEB_SEARCH_ADVANCED_TOOL = "web_search_advanced_exa"
WEB_FETCH_TOOL = "web_fetch_exa"

_ALLOWED_TOOLS = frozenset({WEB_SEARCH_TOOL, WEB_SEARCH_ADVANCED_TOOL, WEB_FETCH_TOOL})

MAX_NUM_RESULTS = 10
SNIPPET_CHARS = 300
FETCH_CHARS = 3000
MAX_REQUESTS_PER_MINUTE = 5
MAX_MCP_BODY_CHARS = 256 * 1024
MCP_ERROR_CHARS = 200

_MCP_ERROR_CODE_RE = re.compile(r"-?\d{3,}")
_MCP_ERROR_PREFIX_RE = re.compile(r"^\s*MCP error\s+-?\d+:\s*")


def _env_int(name: str, default: int) -> int:
    """Strict int parsing: ``"10.9"`` is rejected (no silent truncation)."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except (TypeError, ValueError):
        return default


def _env_str(name: str, default: str) -> str:
    """Blank env values fall back to the default (never an empty string)."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip()


@dataclass(frozen=True, slots=True)
class ExaToolConfig:
    """Per-module Exa config holding the plan §5 A3/A4 defaults.

    Reads env overrides via :meth:`from_env` or the single source of truth
    via :meth:`from_settings`. No IO at import (or at construction).
    """

    api_key: str | None = None
    mcp_url: str = DEFAULT_EXA_MCP_URL
    timeout_s: float = 15.0
    max_results: int = 10
    max_age_hours: int = 48
    max_fetch_urls: int = 3
    cache_minutes: int = 30
    include_domains: tuple[str, ...] = EXA_INCLUDE_DOMAINS

    @classmethod
    def from_env(cls) -> ExaToolConfig:
        """Build config from the environment, falling back to plan defaults."""
        raw_key = os.environ.get("EXA_API_KEY", "")
        return cls(
            api_key=raw_key.strip() or None,
            mcp_url=_env_str("EXA_MCP_URL", DEFAULT_EXA_MCP_URL),
            max_results=_env_int("EXA_MAX_RESULTS", 10),
            max_age_hours=_env_int("EXA_MAX_AGE_HOURS", 48),
            max_fetch_urls=_env_int("EXA_MAX_FETCH_URLS", 3),
            cache_minutes=_env_int("EXA_CACHE_MINUTES", 30),
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> ExaToolConfig:
        """Build from ``Settings`` (single source of truth, I4)."""
        key = (settings.exa_api_key or "").strip() or None
        return cls(
            api_key=key,
            mcp_url=settings.exa_mcp_url,
            max_results=settings.exa_max_results,
            max_age_hours=settings.exa_max_age_hours,
            max_fetch_urls=settings.exa_max_fetch_urls,
            cache_minutes=settings.exa_cache_minutes,
        )


class _RateLimiter:
    """In-process token bucket: at most ``max_calls`` live calls per window.

    Same per-run scope note: the bucket lives on the executor
    instance, which the pipeline constructs per run — so the 5/min cap bounds
    single-run bursts (2 searches + 1 fetch), not cross-run throughput.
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


def _domains_hash(domains: tuple[str, ...]) -> str:
    """Short stable hash of the domain pinning set for cache keys."""
    normalized = "|".join(sorted(d.strip().lower() for d in domains if d.strip()))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _collapse(text: str, limit: int) -> str:
    """Collapse whitespace and cap length (snippets/bodies stay one line-ish)."""
    collapsed = " ".join(text.split())
    return collapsed[:limit]


def _extract_mcp_body(text: str) -> dict[str, Any] | None:
    """Pull the last JSON-RPC body out of a plain-JSON or SSE response.

    MCP Streamable-HTTP may reply ``application/json`` or
    ``text/event-stream`` framing (``data: {...}`` lines). Returns the parsed
    body dict, or None when nothing JSON-shaped was found.
    """
    chunks: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("data:"):
            stripped = stripped[5:].strip()
        if not stripped or stripped == "[DONE]":
            continue
        if stripped.startswith("{"):
            chunks.append(stripped)
    stripped_all = text.strip()
    if not chunks and stripped_all.startswith("{"):
        chunks.append(stripped_all)
    for raw in reversed(chunks):
        try:
            body = json.loads(raw)
        except ValueError:
            continue
        if isinstance(body, dict):
            return body
    return None


def _search_items(result: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Extract ``(title, url, snippet)`` triples from an MCP search result."""
    texts: list[str] = []
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                texts.append(item["text"])
    items: list[tuple[str, str, str]] = []
    for text in texts:
        try:
            parsed = json.loads(text)
        except ValueError:
            continue
        entries: Any = None
        if isinstance(parsed, dict):
            entries = parsed.get("results")
        elif isinstance(parsed, list):
            entries = parsed
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            title = entry.get("title")
            url = entry.get("url")
            snippet = (
                entry.get("text")
                or entry.get("snippet")
                or entry.get("highlight")
                or entry.get("summary")
                or ""
            )
            items.append(
                (
                    title.strip() if isinstance(title, str) else "",
                    url.strip() if isinstance(url, str) else "",
                    snippet if isinstance(snippet, str) else "",
                )
            )
    if not items and texts:
        items.append(("", "", "\n".join(texts)))
    return items


def _fetch_text(result: dict[str, Any]) -> str:
    """Extract the article body text from an MCP fetch result."""
    texts: list[str] = []
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                texts.append(item["text"])
    bodies: list[str] = []
    for text in texts:
        try:
            parsed = json.loads(text)
        except ValueError:
            bodies.append(text)
            continue
        if isinstance(parsed, dict):
            results = parsed.get("results")
            if isinstance(results, list) and results and isinstance(results[0], dict):
                first = results[0]
                body = (
                    first.get("text") or first.get("content") or first.get("markdown") or ""
                )
                bodies.append(body if isinstance(body, str) else text)
                continue
            for key in ("content", "text", "markdown"):
                value = parsed.get(key)
                if isinstance(value, str) and value.strip():
                    bodies.append(value)
                    break
            else:
                bodies.append(text)
        else:
            bodies.append(text)
    return "\n".join(bodies)


def _mcp_error_code(error: Any) -> str:
    """Best-effort JSON-RPC error code (``-32602``) from an ``error`` member."""
    if isinstance(error, dict):
        code = error.get("code")
        if isinstance(code, (int, str)) and not isinstance(code, bool):
            return str(code)
    match = _MCP_ERROR_CODE_RE.search(str(error))
    return match.group(0) if match else "unknown"


def _mcp_error_marker(error: Any) -> str:
    """Structured, machine-readable marker that preserves the MCP error code."""
    detail = _collapse(str(error), MCP_ERROR_CHARS)
    return f"error: exa-mcp-{_mcp_error_code(error)}: {detail}"


def _result_error_marker(result: dict[str, Any]) -> str | None:
    """Per-call error marker from an MCP tool result (``isError`` or ``MCP error`` text).

    Exa returns per-URL problems inside a successful ``result`` (either
    ``isError: true`` or plain ``MCP error -32602: ...`` text), so the code is
    preserved here instead of being flattened into an opaque bad-payload string.
    """
    text = _fetch_text(result).strip()
    if result.get("isError") is not True and "MCP error" not in text:
        return None
    stripped = _MCP_ERROR_PREFIX_RE.sub("", text) or "tool reported an error"
    detail = _collapse(stripped, MCP_ERROR_CHARS)
    return f"error: exa-mcp-{_mcp_error_code(text)}: {detail}"


class ExaMCPToolExecutor(ToolExecutor):
    """MCP-backed executor for the 3 Exa tools (plan §5 A3).

    ``transport`` is an ``httpx`` transport (tests pass ``MockTransport`` —
    no test touches the network). ``cache`` is a :class:`NewsCache` over any
    db handle; ``None`` means live-or-error with no caching.
    """

    def __init__(
        self,
        config: ExaToolConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        cache: NewsCache | None = None,
    ) -> None:
        self._config = config
        self._transport = transport
        self._cache = cache
        self._limiter = _RateLimiter(MAX_REQUESTS_PER_MINUTE)
        self._next_id = 0

    @property
    def config(self) -> ExaToolConfig:
        """Expose the backing config (lets callers read real values)."""
        return self._config

    @property
    def max_age_hours(self) -> int:
        """Real max-age value so getattr chains find it (no hardcoded 48)."""
        return self._config.max_age_hours

    async def execute(self, name: str, args: dict[str, Any]) -> str:
        """Run one Exa tool; every failure becomes an ``error:`` string."""
        try:
            return await self._execute_inner(name, args)
        except Exception as exc:  # noqa: BLE001 -- executor must never raise
            logger.warning(
                "exa: executor failed",
                extra={"tool": name, "error": type(exc).__name__},
            )
            return f"error: exa-error-{type(exc).__name__}"

    async def _execute_inner(self, name: str, args: dict[str, Any]) -> str:
        # Blocklist: agent_run is disabled (defense in depth even if the model
        # hallucinates it). Never forwarded to MCP.
        if not isinstance(name, str) or name == "agent_run" or name not in _ALLOWED_TOOLS:
            logger.warning("exa: blocked tool call", extra={"tool": name})
            return "error: tool-not-allowed (agent_run is disabled)"
        if not isinstance(args, dict):
            return "error: invalid-args"
        if self._config.api_key is None:
            return "error: exa-key-absent"
        if not self._limiter.allow():
            return "error: exa-rate-limited"
        if name == WEB_FETCH_TOOL:
            return await self._execute_fetch(args)
        return await self._execute_search(name, args)

    async def _execute_search(self, name: str, args: dict[str, Any]) -> str:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return "error: invalid-args"
        query = query.strip()

        try:
            num_results = int(args.get("numResults", self._config.max_results))
        except (TypeError, ValueError):
            num_results = self._config.max_results
        num_results = max(1, min(MAX_NUM_RESULTS, num_results))
        # Belt-and-braces: honor a smaller operator cap from config too.
        with contextlib.suppress(TypeError, ValueError):
            num_results = min(num_results, max(1, int(self._config.max_results)))

        domains: tuple[str, ...] = ()
        mcp_args: dict[str, Any] = {"query": query, "numResults": num_results}
        if name == WEB_SEARCH_ADVANCED_TOOL:
            raw_domains = args.get("includeDomains")
            if raw_domains is None:
                domains = tuple(self._config.include_domains)
            elif isinstance(raw_domains, list) and all(
                isinstance(d, str) and d.strip() for d in raw_domains
            ):
                domains = tuple(d.strip() for d in raw_domains)
            else:
                return "error: invalid-args"
            mcp_args["includeDomains"] = list(domains)
            max_age = args.get("maxAgeHours", self._config.max_age_hours)
            try:
                mcp_args["maxAgeHours"] = float(max_age)
            except (TypeError, ValueError):
                return "error: invalid-args"
            start_date = args.get("startPublishedDate")
            if start_date is not None:
                if not isinstance(start_date, str) or not start_date.strip():
                    return "error: invalid-args"
                mcp_args["startPublishedDate"] = start_date.strip()

        key = f"exa:{name}:{query.strip().lower()}:{_domains_hash(domains)}"
        now = datetime.now(UTC)
        record = await self._load_record(key)
        if record is not None and headlines_are_fresh(
            record, max_age_minutes=self._config.cache_minutes, now=now
        ):
            lines = _docs_to_lines(record.headlines)
            if lines:
                return "[cached] " + " | ".join(lines)

        result = await self._mcp_call(name, mcp_args)
        if isinstance(result, str):  # error string from the transport layer
            return result
        items = _search_items(result)[:num_results]
        if not items:
            return "error: exa-empty (no results)"
        lines = [
            f"- {title} | {url} | {_collapse(snippet, SNIPPET_CHARS)}"
            for title, url, snippet in items
        ]
        await self._save_record(
            key,
            [
                {
                    "title": title,
                    "url": url,
                    "description": _collapse(snippet, SNIPPET_CHARS),
                }
                for title, url, snippet in items
            ],
            now=now,
        )
        return " | ".join(lines)

    async def _execute_fetch(self, args: dict[str, Any]) -> str:
        urls = args.get("urls")
        if (
            not isinstance(urls, list)
            or not urls
            or len(urls) > self._config.max_fetch_urls
            or not all(isinstance(u, str) and u.strip() for u in urls)
        ):
            return "error: invalid-args"
        sections: list[str] = []
        ok = 0
        errors = 0
        for url in urls:
            cleaned = url.strip()
            result = await self._mcp_call(WEB_FETCH_TOOL, {"urls": [cleaned]})
            if isinstance(result, str):  # per-URL transport error; keep going
                sections.append(f"## {cleaned}\n{result}")
                errors += 1
                continue
            result_error = _result_error_marker(result)
            if result_error is not None:  # per-URL MCP error inside a 200 result
                sections.append(f"## {cleaned}\n{result_error}")
                errors += 1
                continue
            sections.append(f"## {cleaned}\n{_collapse(_fetch_text(result), FETCH_CHARS)}")
            ok += 1
        sections.append(f"fetch-summary: {ok} ok, {errors} error")
        return "\n\n".join(sections)

    async def _mcp_call(self, mcp_name: str, mcp_args: dict[str, Any]) -> dict[str, Any] | str:
        """POST one MCP ``tools/call``; returns the result dict or an error string."""
        self._next_id += 1
        body = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": "tools/call",
            "params": {"name": mcp_name, "arguments": mcp_args},
        }
        headers = {
            "x-api-key": self._config.api_key or "",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        try:
            async with httpx.AsyncClient(
                transport=self._transport, timeout=self._config.timeout_s
            ) as client:
                response = await client.post(self._config.mcp_url, headers=headers, json=body)
        except httpx.HTTPError as exc:
            logger.warning("exa: live call unreachable", extra={"error": str(exc)[:200]})
            return "error: exa-unreachable"
        if response.status_code != 200:
            logger.warning(
                "exa: live call HTTP error",
                extra={"status": response.status_code, "body": response.text[:200]},
            )
            return f"error: exa-http-{response.status_code}"
        content_type = str(response.headers.get("content-type", "") or "")
        lowered = content_type.lower()
        if "json" not in lowered and "event-stream" not in lowered:
            logger.warning("exa: bad payload", extra={"content_type": content_type[:100]})
            return "error: exa-bad-payload"
        raw_text = response.text[:MAX_MCP_BODY_CHARS]
        parsed = _extract_mcp_body(raw_text)
        if parsed is None:
            logger.warning("exa: bad payload", extra={"body": raw_text[:200]})
            return "error: exa-bad-payload"
        if "error" in parsed:
            logger.warning(
                "exa: MCP error", extra={"error": str(parsed.get("error"))[:200]}
            )
            return _mcp_error_marker(parsed.get("error"))
        result = parsed.get("result")
        if not isinstance(result, dict):
            logger.warning("exa: bad payload", extra={"body": raw_text[:200]})
            return "error: exa-bad-payload"
        return result

    async def _load_record(self, key: str) -> Any | None:
        if self._cache is None:
            return None
        try:
            return await self._cache.load_headlines(key)
        except Exception as exc:  # noqa: BLE001 -- cache must never fail a call
            logger.warning("exa: cache read failed for %s: %s", key, exc)
            return None

    async def _save_record(self, key: str, docs: list[dict[str, Any]], *, now: datetime) -> None:
        if self._cache is None or not docs:
            return
        try:
            await self._cache.save_headlines(key, docs, now=now)
        except Exception as exc:  # noqa: BLE001 -- results beat cache errors
            logger.warning("exa: cache save failed for %s: %s", key, exc)


def _docs_to_lines(docs: list[dict[str, Any]]) -> list[str]:
    """Rebuild formatted search lines from cached docs."""
    lines: list[str] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        title = doc.get("title")
        url = doc.get("url")
        description = doc.get("description", "")
        lines.append(
            f"- {title.strip() if isinstance(title, str) else ''} | "
            f"{url.strip() if isinstance(url, str) else ''} | "
            f"{_collapse(description, SNIPPET_CHARS) if isinstance(description, str) else ''}"
        )
    return lines


__all__ = ["ExaToolConfig", "ExaMCPToolExecutor"]
