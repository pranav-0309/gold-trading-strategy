"""Tool-loop tests (plan §9, step 1; §5 A2).

``httpx.MockTransport`` for the real ``OpenRouterClient.chat_with_tools``
(one tool call then final JSON, usage summed across rounds, max-iters
exhaustion, executor faults) plus a ``FakeLLM.script_tools`` replay proving
the calculator runs for real through the scripted path.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.llm.client import MalformedResponse, OpenRouterClient
from app.llm.config import AgentLLMConfig
from app.llm.fake import FakeLLM
from app.llm.tools import CALC_TOOL_NAME, FORECAST_TOOL_SPECS, CalcToolExecutor

FINAL_JSON = json.dumps(
    {
        "direction": "up",
        "expected_move_pct": 0.166,
        "uncertainty": 0.3,
        "rationale": "Calc tool value used verbatim.",
    }
)

CALC_ARGS = {"last_close": 2650.0, "point_last": 2654.4}


def _tool_call_msg(name: str, args: dict[str, Any], *, call_id: str = "call_1") -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ],
                }
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 20},
    }


def _final_msg(
    content: str = FINAL_JSON, *, prompt: int = 5, completion: int = 7
) -> dict[str, Any]:
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion},
    }


def _make_client(
    queued: list[dict[str, Any]],
) -> tuple[OpenRouterClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=queued.pop(0))

    client = OpenRouterClient(
        AgentLLMConfig(openrouter_api_key="test"),
        transport=httpx.MockTransport(handler),
        backoff_base_s=0.0,
    )
    return client, seen


async def test_one_tool_call_then_final_json_sums_usage() -> None:
    client, seen = _make_client([_tool_call_msg(CALC_TOOL_NAME, CALC_ARGS), _final_msg()])
    result = await client.chat_with_tools(
        "forecast",
        "system",
        "user",
        tools=FORECAST_TOOL_SPECS,
        execute=CalcToolExecutor().execute,
        max_iters=2,
    )
    assert result.raw == FINAL_JSON
    assert len(result.tool_calls) == 1
    record = result.tool_calls[0]
    assert record.name == CALC_TOOL_NAME
    assert record.args == CALC_ARGS
    assert json.loads(record.result_preview)["expected_move_pct"] == 0.166
    # Usage is summed across both rounds (10+5 prompt, 20+7 completion).
    assert (result.prompt_tokens, result.completion_tokens) == (15, 27)
    assert len(seen) == 2
    first_payload = json.loads(seen[0].content.decode("utf-8"))
    assert first_payload["tool_choice"] == "auto"
    assert first_payload["tools"] == FORECAST_TOOL_SPECS
    assert first_payload["reasoning"] == {"effort": "high"}
    assert first_payload["reasoning_effort"] == "high"
    assert first_payload["thinking"] == {"type": "enabled"}
    # The tool result is fed back as a tool message on the second POST.
    second_payload = json.loads(seen[1].content.decode("utf-8"))
    roles = [msg["role"] for msg in second_payload["messages"]]
    assert roles[-2:] == ["assistant", "tool"]
    assert "expected_move_pct" in second_payload["messages"][-1]["content"]


async def test_max_iters_exhaustion_raises_malformed() -> None:
    client, _ = _make_client(
        [_tool_call_msg(CALC_TOOL_NAME, CALC_ARGS), _tool_call_msg(CALC_TOOL_NAME, CALC_ARGS)]
    )
    with pytest.raises(MalformedResponse) as excinfo:
        await client.chat_with_tools(
            "forecast",
            "system",
            "user",
            tools=FORECAST_TOOL_SPECS,
            execute=CalcToolExecutor().execute,
            max_iters=2,
        )
    assert excinfo.value.agent == "forecast"
    assert "tool loop exhausted" in excinfo.value.reason


async def test_final_round_forces_answer_without_tools() -> None:
    """The last round drops ``tools`` so the model must answer."""
    client, seen = _make_client([_tool_call_msg(CALC_TOOL_NAME, CALC_ARGS), _final_msg()])
    result = await client.chat_with_tools(
        "forecast",
        "system",
        "user",
        tools=FORECAST_TOOL_SPECS,
        execute=CalcToolExecutor().execute,
        max_iters=2,
    )
    assert result.raw == FINAL_JSON
    first = json.loads(seen[0].content.decode("utf-8"))
    final = json.loads(seen[1].content.decode("utf-8"))
    assert first["tool_choice"] == "auto"
    assert first["tools"] == FORECAST_TOOL_SPECS
    assert "tool_choice" not in final
    assert "tools" not in final


async def test_single_iter_round_keeps_tools_enabled() -> None:
    """``max_iters=1`` keeps the legacy single tool-enabled round."""
    client, seen = _make_client([_final_msg()])
    await client.chat_with_tools(
        "forecast",
        "system",
        "user",
        tools=FORECAST_TOOL_SPECS,
        execute=CalcToolExecutor().execute,
        max_iters=1,
    )
    payload = json.loads(seen[0].content.decode("utf-8"))
    assert payload["tool_choice"] == "auto"
    assert payload["tools"] == FORECAST_TOOL_SPECS


async def test_executor_exception_becomes_error_string() -> None:
    async def boom(name: str, args: dict[str, Any]) -> str:
        raise RuntimeError("executor down")

    client, seen = _make_client([_tool_call_msg(CALC_TOOL_NAME, CALC_ARGS), _final_msg()])
    result = await client.chat_with_tools(
        "forecast",
        "system",
        "user",
        tools=FORECAST_TOOL_SPECS,
        execute=boom,
        max_iters=2,
    )
    assert result.raw == FINAL_JSON
    assert result.tool_calls[0].result_preview == "error: executor-RuntimeError"
    second_payload = json.loads(seen[1].content.decode("utf-8"))
    assert second_payload["messages"][-1]["content"] == "error: executor-RuntimeError"


async def test_fake_llm_script_tools_replays_real_calc() -> None:
    llm = FakeLLM()
    llm.script_tools(
        "forecast",
        [
            {"tool_calls": [{"name": CALC_TOOL_NAME, "args": dict(CALC_ARGS)}]},
            {"final": FINAL_JSON},
        ],
    )
    result = await llm.chat_with_tools(
        "forecast",
        "system",
        "user",
        tools=FORECAST_TOOL_SPECS,
        execute=CalcToolExecutor().execute,
    )
    assert result.raw == FINAL_JSON
    assert len(result.tool_calls) == 1
    assert json.loads(result.tool_calls[0].result_preview)["expected_move_pct"] == 0.166
