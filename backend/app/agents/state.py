"""Shared pipeline state: setup bundle, bar snapshots, step records (plan §8.1).

The setup bundle (detector output: bias, direction, trigger price, timeframe,
reason codes, triggering bar time) plus frozen bar snapshots (M15/H1/H4 passed
by value) is the only trigger-adjacent input a run may start from. TimesFM,
calendar, and headline payloads are injected into the run by the caller —
never fetched by nodes.

``StepRecord`` is the per-agent audit row every node returns: input hash,
output JSON, model, prompt version, latency, tokens, and estimated USD, so the
repository can persist the full transcript and reshape reads to the contract
``AgentRun``. ``RiskInputs``/``RiskVerdict`` live in ``risk_node`` (which may
not import this module — it must stay free of the ``app.llm`` import below).
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from app.broker.base import Bar
from app.llm.client import ChatResult
from app.llm.parsing import ForecastOutput, MacroOutput, TechnicalOutput
from app.timeframes import Timeframe

#: Contract ``AgentRun.setup.bias`` vocabulary.
Bias = Literal["bullish", "bearish", "neutral"]

#: Trade direction vocabulary (detector + trader proposals).
Direction = Literal["long", "short"]

#: Parsed output of any single-analyst node.
AnalystOutput = TechnicalOutput | ForecastOutput | MacroOutput


@dataclass(frozen=True, slots=True)
class SetupBundle:
    """Frozen detector output that triggered this run (plan §8.1)."""

    description: str
    timeframe: Timeframe
    bias: Bias
    direction: Direction
    trigger_price: float
    atr: float
    trigger_time_ms: int
    reason_codes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BarBundle:
    """Frozen bar snapshots the detector saw, passed by value (plan §8.1)."""

    h4: tuple[Bar, ...]
    h1: tuple[Bar, ...]
    m15: tuple[Bar, ...]


@dataclass(frozen=True, slots=True)
class StepRecord:
    """One agent's audit row: inputs hashed, outputs + cost captured."""

    agent: str
    input_hash: str
    output: dict[str, Any]
    model: str
    prompt_version: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    error_code: str | None
    timestamp_ms: int
    cost_usd_actual: float | None = None
    cost_source: Literal["gateway", "missing"] = "missing"
    # Gateway generation id for audit correlation. For tool-loop steps this
    # is the LAST round's response id (one step aggregates N rounds).
    generation_id: str | None = None


@dataclass(frozen=True)
class AnalystResult:
    """One analyst node's outcome: parsed output or an unavailable slot."""

    output: AnalystOutput | None
    error_code: str | None
    step: StepRecord


@dataclass(frozen=True, slots=True)
class TraderProposal:
    """Trader output: a proposed trade (never sized — no lots) or a pass."""

    decision: Literal["trade", "pass"]
    direction: Direction | Literal["none"]
    entry: float | None
    sl: float | None
    tp: float | None
    confidence: float
    rationale: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class RunTotals:
    """Latency/token/cost rollup over one pipeline run (plan §9, step 4)."""

    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    cost_usd_actual: float | None = None
    cost_source: Literal["gateway", "missing"] = "missing"


class LLMClient(Protocol):
    """Structural chat capability nodes need (``FakeLLM`` satisfies this)."""

    async def chat_json(self, agent: str, system: str, user: str) -> ChatResult:
        """Run one JSON chat completion for ``agent``."""
        ...


def sha256_hex(text: str) -> str:
    """Short content hash identifying an agent's exact input snapshot."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def now_ms() -> int:
    """Wall-clock Unix milliseconds for step timestamps."""
    return int(time.time() * 1000.0)


def step_cost(
    prompt_tokens: int, completion_tokens: int, *, price_prompt: float, price_completion: float
) -> float:
    """Estimate one step's USD cost from the config pricing table (plan §9)."""
    return (prompt_tokens / 1000.0) * price_prompt + (completion_tokens / 1000.0) * price_completion


def empty_bars() -> BarBundle:
    """Empty snapshot bundle (tests/degraded paths only)."""
    return BarBundle(h4=(), h1=(), m15=())


__all__ = [
    "AnalystOutput",
    "AnalystResult",
    "BarBundle",
    "Bias",
    "Direction",
    "LLMClient",
    "RunTotals",
    "SetupBundle",
    "StepRecord",
    "TraderProposal",
    "empty_bars",
    "now_ms",
    "sha256_hex",
    "step_cost",
]
