"""Macro agentic-loop + Exa-usage + forecast zero-tool skip tests (review M4).

No network, no weights: ``FakeLLM.script_tools`` replays search->fetch->final
turns while a stub ``ToolExecutor`` returns canned strings (so the tool loop
is exercised for real). Covers: macro happy path step extras
(tools_used/tool_calls/exa_degraded), all-error degraded fallback, the
pipeline ``_exa_usage_from_steps`` reader, and the forecast pure-skip
validator correction (zero tool calls, wrong pct -> corrected).
"""

from __future__ import annotations

import json
from typing import Any

from test_agents_nodes import make_calendar, make_forecast_ok, make_news

from app.agents.forecast_node import compute_expected_move_pct, run_forecast
from app.agents.macro import run_macro
from app.agents.state import StepRecord
from app.llm.config import AgentLLMConfig
from app.llm.fake import FakeLLM
from app.services.pipeline import _exa_usage_from_steps

MACRO_FINAL = json.dumps(
    {
        "sentiment": "bullish",
        "event_risk": "low",
        "confidence": 0.7,
        "rationale": "Search and fetch grounded a mild bullish tilt.",
    }
)


class _CannedExaExecutor:
    """Stub ToolExecutor returning canned search/fetch strings (never raises)."""

    def __init__(self, search: str, fetch: str) -> None:
        self._search = search
        self._fetch = fetch
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, name: str, args: dict[str, Any]) -> str:
        self.calls.append((name, args))
        if name == "web_fetch_exa":
            return self._fetch
        return self._search


def _macro_script(final: str = MACRO_FINAL) -> list[dict[str, Any]]:
    return [
        {"tool_calls": [{"name": "web_search_exa", "args": {"query": "gold Fed"}}]},
        {
            "tool_calls": [
                {"name": "web_fetch_exa", "args": {"urls": ["https://reuters.com/gold-1"]}}
            ]
        },
        {"final": final},
    ]


async def test_macro_agentic_happy_path_records_tool_extras() -> None:
    llm = FakeLLM()
    llm.script_tools("macro", _macro_script())
    tools = _CannedExaExecutor(
        search="- Gold steadies | https://reuters.com/gold-1 | rate-cut bets grew.",
        fetch="## https://reuters.com/gold-1\nGold held near records.",
    )
    result = await run_macro(make_calendar(), make_news(), llm, AgentLLMConfig(), tools=tools)
    assert result.output is not None
    assert result.output.sentiment == "bullish"
    assert result.error_code is None
    extras = result.step.output
    assert extras["tools_used"] is True
    assert len(extras["tool_calls"]) >= 2
    assert extras["exa_degraded"] is False
    assert len(tools.calls) >= 2


async def test_macro_all_tool_errors_still_emits_valid_output_degraded() -> None:
    llm = FakeLLM()
    llm.script_tools("macro", _macro_script())
    tools = _CannedExaExecutor(
        search="error: exa-http-500",
        fetch="error: exa-unreachable",
    )
    result = await run_macro(make_calendar(), make_news(), llm, AgentLLMConfig(), tools=tools)
    assert result.output is not None
    assert result.error_code is None
    extras = result.step.output
    assert extras["tools_used"] is True
    assert extras["exa_degraded"] is True


def _step(agent: str, output: dict[str, Any]) -> StepRecord:
    return StepRecord(
        agent=agent,
        input_hash="ab",
        output=output,
        model="m",
        prompt_version="v",
        latency_ms=1.0,
        prompt_tokens=1,
        completion_tokens=1,
        cost_usd=0.0,
        error_code=None,
        timestamp_ms=1,
    )


def test_exa_usage_from_steps_with_tools() -> None:
    steps = [
        _step("technical", {}),
        _step("macro", {"tools_used": True, "tool_calls": [{"a": 1}, {"a": 2}]}),
    ]
    assert _exa_usage_from_steps(steps) == (True, 2)


def test_exa_usage_from_steps_legacy_path() -> None:
    assert _exa_usage_from_steps([_step("macro", {})]) == (False, 0)
    assert _exa_usage_from_steps([_step("technical", {})]) == (False, 0)
    assert _exa_usage_from_steps([]) == (False, 0)


async def test_forecast_zero_tool_call_wrong_pct_is_corrected() -> None:
    target = make_forecast_ok()
    last_close = target.last_closes[0]
    point_last = target.point[0][-1] if target.point is not None else last_close
    truth = compute_expected_move_pct(last_close, point_last)
    wrong = 0.99 if truth != 0.99 else 0.5
    llm = FakeLLM()
    llm.script_tools(
        "forecast",
        [
            {
                "final": json.dumps(
                    {
                        "direction": "up",
                        "expected_move_pct": wrong,
                        "uncertainty": 0.3,
                        "rationale": "Answered directly without calling the calculator.",
                    }
                )
            }
        ],
    )
    result = await run_forecast(target, llm, AgentLLMConfig())
    assert result.output is not None
    assert result.output.expected_move_pct == truth
    assert result.step.output["move_pct_corrected"] is True
    assert result.step.output["llm_move_pct"] == wrong
    assert result.step.output["tool_calls"] == []
