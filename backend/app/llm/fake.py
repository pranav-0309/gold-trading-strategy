"""Scripted ``FakeLLM`` for tests: per-agent JSON with zero network.

Mirrors the ``broker/fake.py`` pattern — script the state you need via public
attributes and inject failures with ``fail_with``, which maps an agent name to
the exception that agent's call should raise::

    llm.script("technical", {"direction": "long", "confidence": 0.8, "rationale": "..."})
    llm.fail_with["trader"] = LLMTimeout("trader", "scripted timeout")

Convenience fault modes: ``script_malformed(agent)`` serves a body that fails
strict parsing, ``script_timeout(agent)`` raises ``LLMTimeout``. Every call is
recorded in ``calls`` as ``(agent, system, user)`` tuples for assertions.
"""

import time
from dataclasses import dataclass, field
from typing import Any, Literal

from app.llm.client import ChatResult, ChatResultWithCalls, LLMError, LLMTimeout
from app.llm.config import AgentLLMConfig
from app.llm.parsing import AGENT_NAMES, MalformedResponse
from app.llm.tools import ToolCallRecord

DEFAULT_SCRIPTS: dict[str, str] = {
    "technical": (
        '{"direction": "long", "confidence": 0.75, "rationale": "H4/H1 aligned up, '
        'M15 pullback into support."}'
    ),
    "forecast": (
        '{"direction": "up", "expected_move_pct": 0.25, "uncertainty": 0.3, '
        '"rationale": "Bands narrow, point forecast higher across horizon."}'
    ),
    "macro": (
        '{"sentiment": "neutral", "event_risk": "none", "confidence": 0.6, '
        '"rationale": "No high-impact USD events nearby; headlines quiet."}'
    ),
    # ATR-consistent with the shared make_setup() fixture (atr=2.0, mult=1.5,
    # rr=2.0): sl = 2650 - 3.0, tp = 2650 + 6.0 — the I2 cross-check passes.
    "trader": (
        '{"decision": "trade", "direction": "long", "entry": 2650.0, "sl": 2647.0, '
        '"tp": 2656.0, "confidence": 0.7, "rationale": "Analysts agree; ATR stop respected."}'
    ),
}

MALFORMED_BODY = "The market looks bullish today, definitely buy the dip!"

TIMEOUT_MESSAGE = "FakeLLM: scripted timeout"


@dataclass
class FakeLLM:
    """A scripted, in-memory LLM used by the agent/graph test suites."""

    config: AgentLLMConfig = field(default_factory=AgentLLMConfig)
    scripts: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_SCRIPTS))
    fail_with: dict[str, LLMError] = field(default_factory=dict)
    usage_prompt_tokens: int = 10
    usage_completion_tokens: int = 20
    latency_ms: float = 1.0
    calls: list[tuple[str, str, str]] = field(default_factory=list)
    tool_scripts: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # Optional gateway-cost audit hooks (M7). Defaults mirror ChatResult so
    # existing tests pass unchanged; set them to script gateway costs.
    cost_usd_actual: float | None = None
    cost_source: Literal["gateway", "missing"] = "missing"
    generation_id: str | None = None

    def script(self, agent: str, body: str) -> str:
        """Serve ``body`` for ``agent`` on the next (and every) call."""
        self._check_agent(agent)
        self.scripts[agent] = body
        return body

    def script_malformed(self, agent: str) -> str:
        """Serve a prose body that fails strict parsing for ``agent``."""
        return self.script(agent, MALFORMED_BODY)

    def script_timeout(self, agent: str) -> None:
        """Make ``agent`` raise ``LLMTimeout`` on every call."""
        self._check_agent(agent)
        self.fail_with[agent] = LLMTimeout(agent, TIMEOUT_MESSAGE)

    async def chat_json(self, agent: str, system: str, user: str) -> ChatResult:
        """Return the scripted body wrapped as a ``ChatResult``."""
        self._check_agent(agent)
        self.calls.append((agent, system, user))
        error = self.fail_with.get(agent)
        if error is not None:
            raise error
        model = self.config.model_for(agent)
        return ChatResult(
            agent=agent,
            model=model,
            raw=self.scripts[agent],
            prompt_tokens=self.usage_prompt_tokens,
            completion_tokens=self.usage_completion_tokens,
            latency_ms=self.latency_ms,
            cost_usd_actual=self.cost_usd_actual,
            cost_source=self.cost_source,
            generation_id=self.generation_id,
        )

    def script_tools(self, agent: str, turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Script tool-call turns then a final JSON turn for ``agent``.

        Each turn is either ``{"tool_calls": [{"name": ..., "args": {...},
        "result": "..."}]}`` or ``{"final": "<json string>"}``. Tool turns
        call the passed ``execute`` for real when one is given (so
        ``CalcToolExecutor`` is exercised); the canned ``"result"`` is used
        only when ``execute`` is ``None``.
        """
        self._check_agent(agent)
        self.tool_scripts[agent] = list(turns)
        return turns

    async def chat_with_tools(
        self,
        agent: str,
        system: str,
        user: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        execute: Any = None,
        max_iters: int = 4,
        model: str | None = None,
    ) -> ChatResultWithCalls:
        """Replay scripted tool turns, executing calls via ``execute``."""
        _ = tools
        self._check_agent(agent)
        self.calls.append((agent, system, user))
        error = self.fail_with.get(agent)
        if error is not None:
            raise error
        if agent not in self.tool_scripts:
            raise AssertionError(
                f"FakeLLM: no tool script for {agent!r}; call script_tools first"
            )
        records: list[ToolCallRecord] = []
        final: str | None = None
        script = self.tool_scripts[agent]
        tool_turns = sum(1 for turn in script if "tool_calls" in turn)
        final_candidate = next(
            (turn["final"] for turn in reversed(script) if isinstance(turn.get("final"), str)),
            "",
        )
        if tool_turns + 1 > max_iters:
            raise MalformedResponse(agent, "tool loop exhausted", final_candidate)
        for turn in script:
            if "final" in turn:
                final = turn["final"]
            elif "tool_calls" in turn:
                scripted_calls = turn["tool_calls"] or []
                for call in scripted_calls:
                    name = call.get("name", "")
                    args = dict(call.get("args", {}))
                    started = time.perf_counter()
                    if execute is not None:
                        try:
                            result = await execute(name, args)
                        except Exception as exc:  # noqa: BLE001 -- mirror client
                            result = f"error: executor-{type(exc).__name__}"
                    else:
                        result = call.get("result", "")
                    if not isinstance(result, str):
                        result = str(result)
                    latency_ms = (time.perf_counter() - started) * 1000.0
                    records.append(
                        ToolCallRecord(
                            name=name,
                            args=args,
                            result_preview=result[:2000],
                            latency_ms=latency_ms,
                        )
                    )
        if not isinstance(final, str) or not final:
            raise AssertionError(
                f"FakeLLM: tool script for {agent!r} has no final JSON turn"
            )
        return ChatResultWithCalls(
            agent=agent,
            model=model or self.config.model_for(agent),
            raw=final,
            prompt_tokens=self.usage_prompt_tokens,
            completion_tokens=self.usage_completion_tokens,
            latency_ms=self.latency_ms,
            cost_usd_actual=self.cost_usd_actual,
            cost_source=self.cost_source,
            generation_id=self.generation_id,
            tool_calls=tuple(records),
        )

    @staticmethod
    def _check_agent(agent: str) -> None:
        if agent not in AGENT_NAMES:
            raise ValueError(f"Unknown agent {agent!r}; expected one of {AGENT_NAMES}")


__all__ = ["DEFAULT_SCRIPTS", "MALFORMED_BODY", "TIMEOUT_MESSAGE", "FakeLLM"]
