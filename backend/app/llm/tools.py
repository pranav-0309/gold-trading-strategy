"""Tool specs + executor protocol for agentic LLM loops (plan §5 Phase A, A1).

Pure module: no network, no settings access. OpenAI function-tool shaped
dicts are passed to ``chat_with_tools``; executors turn ``(name, args)``
into result strings and never raise — errors become ``"error: <code>"``
strings so the model can adapt in-loop.
"""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass
from typing import Any, Protocol

logger = logging.getLogger(__name__)

CALC_TOOL_NAME = "calculate_expected_move_pct"
WEB_SEARCH_TOOL_NAME = "web_search_exa"
WEB_SEARCH_ADVANCED_TOOL_NAME = "web_search_advanced_exa"
WEB_FETCH_TOOL_NAME = "web_fetch_exa"

#: Exact allowlist (plan §3.2). ``agent_run`` is never registered (plan §5 A3).
ALLOWLIST = frozenset(
    {
        WEB_SEARCH_TOOL_NAME,
        WEB_FETCH_TOOL_NAME,
        WEB_SEARCH_ADVANCED_TOOL_NAME,
        CALC_TOOL_NAME,
    }
)

EXPECTED_MOVE_PCT_MIN = -10.0
EXPECTED_MOVE_PCT_MAX = 10.0


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    """One executed tool call for step-log audit (plan §4)."""

    name: str
    args: dict[str, Any]
    result_preview: str
    latency_ms: float


class ToolExecutor(Protocol):
    """Executor boundary: returns a result string, never raises (plan §5 A1)."""

    async def execute(self, name: str, args: dict[str, Any]) -> str:
        """Execute tool ``name`` with ``args``; errors become ``error:`` strings."""
        ...  # pragma: no cover


WEB_SEARCH_SPEC: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": WEB_SEARCH_TOOL_NAME,
        "description": "Quick Exa web search for fresh market headlines.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query."},
                "numResults": {"type": "integer", "default": 10, "minimum": 1, "maximum": 10},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}

WEB_SEARCH_ADVANCED_SPEC: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": WEB_SEARCH_ADVANCED_TOOL_NAME,
        "description": (
            "Filtered Exa search pinned to trusted domains with freshness cutoff. "
            "Preferred for trading."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query."},
                "includeDomains": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Domains to pin results to.",
                },
                "startPublishedDate": {
                    "type": "string",
                    "description": "ISO date cutoff, e.g. 2026-09-11.",
                },
                "maxAgeHours": {
                    "type": "number",
                    "description": "Freshness cutoff in hours (<= 48 preferred).",
                },
                "numResults": {"type": "integer", "default": 10, "minimum": 1, "maximum": 10},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}

WEB_FETCH_SPEC: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": WEB_FETCH_TOOL_NAME,
        "description": "Fetch 1-3 article bodies as clean markdown for grounding.",
        "parameters": {
            "type": "object",
            "properties": {
                "urls": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 3,
                    "minItems": 1,
                    "description": "Article URLs to fetch (max 3).",
                },
            },
            "required": ["urls"],
            "additionalProperties": False,
        },
    },
}

CALC_TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": CALC_TOOL_NAME,
        "description": (
            "Compute expected move pct as (point_last - last_close) / last_close * 100, "
            "clamped to [-10, 10], rounded to 3 decimals."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "last_close": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "description": "Last XAU close price (> 0).",
                },
                "point_last": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "description": "Last point-forecast XAU value (> 0).",
                },
            },
            "required": ["last_close", "point_last"],
            "additionalProperties": False,
        },
    },
}

#: Macro may call only the 3 Exa tools (plan §3.2).
MACRO_TOOL_SPECS: list[dict[str, Any]] = [
    WEB_SEARCH_SPEC,
    WEB_SEARCH_ADVANCED_SPEC,
    WEB_FETCH_SPEC,
]

#: Forecast may call only the calculator (plan §3.2).
FORECAST_TOOL_SPECS: list[dict[str, Any]] = [CALC_TOOL_SPEC]


def compute_expected_move_pct(last_close: float, point_last: float) -> float:
    """Pure pct helper shared by the executor (plan §5 C2 validator)."""
    pct = (point_last - last_close) / last_close * 100.0
    clamped = min(EXPECTED_MOVE_PCT_MAX, max(EXPECTED_MOVE_PCT_MIN, pct))
    return round(clamped, 3)


class CalcToolExecutor:
    """Local executor for ``calculate_expected_move_pct`` (plan §5 A1).

    Pure, no network. Any unknown tool name returns
    ``"error: tool-not-allowed"``; bad prices return
    ``"error: invalid-price ..."``. Never raises.
    """

    async def execute(self, name: str, args: dict[str, Any]) -> str:
        """Run the calculator tool; errors become ``error:`` strings."""
        started = time.perf_counter()
        try:
            if name != CALC_TOOL_NAME:
                logger.warning("llm.tools blocked call", extra={"tool": name})
                return "error: tool-not-allowed"
            try:
                last_close = float(args.get("last_close"))
                point_last = float(args.get("point_last"))
            except (TypeError, ValueError):
                return "error: invalid-price last_close and point_last must be numbers"
            if (
                not math.isfinite(last_close)
                or not math.isfinite(point_last)
                or last_close <= 0
                or point_last <= 0
            ):
                return (
                    "error: invalid-price last_close and point_last must be positive finite numbers"
                )
            pct = compute_expected_move_pct(last_close, point_last)
            return json.dumps({"expected_move_pct": pct})
        except Exception as exc:  # noqa: BLE001 -- executor must never raise
            logger.warning("llm.tools calc failed", extra={"error": str(exc)})
            return f"error: invalid-price {exc}"
        finally:
            _ = (time.perf_counter() - started) * 1000.0


__all__ = [
    "ALLOWLIST",
    "CALC_TOOL_NAME",
    "CALC_TOOL_SPEC",
    "EXPECTED_MOVE_PCT_MAX",
    "EXPECTED_MOVE_PCT_MIN",
    "FORECAST_TOOL_SPECS",
    "MACRO_TOOL_SPECS",
    "WEB_FETCH_SPEC",
    "WEB_FETCH_TOOL_NAME",
    "WEB_SEARCH_ADVANCED_SPEC",
    "WEB_SEARCH_ADVANCED_TOOL_NAME",
    "WEB_SEARCH_SPEC",
    "WEB_SEARCH_TOOL_NAME",
    "CalcToolExecutor",
    "ToolCallRecord",
    "ToolExecutor",
    "compute_expected_move_pct",
]
