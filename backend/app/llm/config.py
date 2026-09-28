"""Per-agent LLM configuration for the Phase 4 agent pipeline (plan §7.1).

``AgentLLMConfig`` is intentionally a plain dataclass with ``from_env()``
overrides — a later wiring agent moves these fields into ``Settings`` and
``.env.example``. Nothing here is read at import time; call ``from_env()``
(or pass explicit values in tests) to resolve configuration.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.settings import Settings

DEFAULT_MODEL = "zai/glm-5.3-flash"
AI_GATEWAY_BASE_URL = "https://ai-gateway.vercel.sh/v1"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_TIMEOUT_S = 60.0
PROMPT_VERSION = "phase4-v2"

# USD per 1K tokens, calibrated 2026-09-27 against gateway-actual costs rather
# than Sonnet-class guesses. Basis: the 91 ``llm_usage`` rows in Mongo
# (``gold_trading``, ``costSource="gateway"``) that carry both ``costUsd`` and
# token counts. A two-variable least-squares fit of
# ``cost = promptTokens/1K * rp + completionTokens/1K * rc`` over the 50
# default-model (``zai/glm-5.3-flash``) calls reproduces their summed cost
# exactly (0.012970 USD) at rp=0.00015, rc=0.00050 (i.e. ~$0.15/M prompt and
# ~$0.50/M completion). The previous flat Sonnet estimate (0.003/0.015) was
# ~10-25x too high for the current models (post-mortem: ~$0.0068/run actual vs
# ~$0.078/run estimated). Models whose rates differ can be pinned exactly via
# ``price_table`` (observed 2026-09-27: ``zai/glm-5.3`` ~= 0.00148/0.00407,
# ``deepseek/deepseek-v4.1-flash`` ~= 0.00021/0.00200).
PRICE_PER_1K_PROMPT_USD = 0.00015
PRICE_PER_1K_COMPLETION_USD = 0.0005

AGENT_NAMES = ("technical", "forecast", "macro", "trader")

REASONING_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")

_DEFAULT_TEMPERATURES = {
    "technical": 0.2,
    "forecast": 0.2,
    "macro": 0.3,
    "trader": 0.2,
}


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return float(raw)


@dataclass(frozen=True)
class AgentLLMConfig:
    """Model strings, generation params, and transport knobs for LLM agents.

    Per-agent ``model_*`` fields default to ``None``, meaning "use
    ``default_model``" — mirroring the plan's ``AGENT_MODEL_*`` overrides that
    default to ``AGENT_DEFAULT_MODEL``. Resolve via ``model_for(agent)``.
    """

    default_model: str = DEFAULT_MODEL
    model_technical: str | None = None
    model_forecast: str | None = None
    model_macro: str | None = None
    model_trader: str | None = None
    temperature_technical: float = _DEFAULT_TEMPERATURES["technical"]
    temperature_forecast: float = _DEFAULT_TEMPERATURES["forecast"]
    temperature_macro: float = _DEFAULT_TEMPERATURES["macro"]
    temperature_trader: float = _DEFAULT_TEMPERATURES["trader"]
    openrouter_api_key: str | None = None
    openrouter_base_url: str = OPENROUTER_BASE_URL
    ai_gateway_api_key: str | None = None
    ai_gateway_base_url: str = AI_GATEWAY_BASE_URL
    reasoning_effort_technical: str = "high"
    reasoning_effort_forecast: str = "high"
    reasoning_effort_macro: str = "high"
    reasoning_effort_trader: str = "high"
    openrouter_timeout_s: float = OPENROUTER_TIMEOUT_S
    http_referer: str | None = None
    x_title: str | None = None
    prompt_version: str = PROMPT_VERSION
    price_per_1k_prompt_usd: float = PRICE_PER_1K_PROMPT_USD
    price_per_1k_completion_usd: float = PRICE_PER_1K_COMPLETION_USD
    # Optional per-model price table, keyed by exact model string with
    # (prompt_per_1k, completion_per_1k) tuples. Falls back to the flat
    # estimates above for unlisted models. Populated in code only (pass
    # explicit tuples per model); there is no env/Settings serialization —
    # the flat ``LLM_PRICE_PER_1K_*`` rates apply unless a caller passes a
    # table explicitly.
    price_table: dict[str, tuple[float, float]] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> AgentLLMConfig:
        """Build a config from process env, falling back to plan defaults."""
        default_model = os.environ.get("AGENT_DEFAULT_MODEL") or DEFAULT_MODEL

        def override(name: str) -> str | None:
            raw = os.environ.get(name)
            return raw if raw and raw.strip() else None

        def reasoning(name: str) -> str:
            raw = os.environ.get(name)
            return raw if raw and raw.strip() else "high"

        return cls(
            default_model=default_model,
            model_technical=override("AGENT_MODEL_TECHNICAL"),
            model_forecast=override("AGENT_MODEL_FORECAST"),
            model_macro=override("AGENT_MODEL_MACRO"),
            model_trader=override("AGENT_MODEL_TRADER"),
            temperature_technical=_env_float(
                "AGENT_TEMPERATURE_TECHNICAL", _DEFAULT_TEMPERATURES["technical"]
            ),
            temperature_forecast=_env_float(
                "AGENT_TEMPERATURE_FORECAST", _DEFAULT_TEMPERATURES["forecast"]
            ),
            temperature_macro=_env_float("AGENT_TEMPERATURE_MACRO", _DEFAULT_TEMPERATURES["macro"]),
            temperature_trader=_env_float(
                "AGENT_TEMPERATURE_TRADER", _DEFAULT_TEMPERATURES["trader"]
            ),
            openrouter_api_key=override("OPENROUTER_API_KEY"),
            openrouter_base_url=os.environ.get("OPENROUTER_BASE_URL") or OPENROUTER_BASE_URL,
            ai_gateway_api_key=override("AI_GATEWAY_API_KEY")
            or override("OPENROUTER_API_KEY"),
            ai_gateway_base_url=os.environ.get("AI_GATEWAY_BASE_URL")
            or os.environ.get("OPENROUTER_BASE_URL")
            or AI_GATEWAY_BASE_URL,
            reasoning_effort_technical=reasoning("AGENT_REASONING_TECHNICAL"),
            reasoning_effort_forecast=reasoning("AGENT_REASONING_FORECAST"),
            reasoning_effort_macro=reasoning("AGENT_REASONING_MACRO"),
            reasoning_effort_trader=reasoning("AGENT_REASONING_TRADER"),
            openrouter_timeout_s=_env_float("OPENROUTER_TIMEOUT_S", OPENROUTER_TIMEOUT_S),
            http_referer=override("OPENROUTER_HTTP_REFERER"),
            x_title=override("OPENROUTER_X_TITLE"),
            # PROMPT_VERSION is deliberately pinned to the constant: prompt
            # text is audit-pinned, so it changes only by deliberate edit,
            # never by env override (I4).
            prompt_version=PROMPT_VERSION,
            price_per_1k_prompt_usd=_env_float("LLM_PRICE_PER_1K_PROMPT", PRICE_PER_1K_PROMPT_USD),
            price_per_1k_completion_usd=_env_float(
                "LLM_PRICE_PER_1K_COMPLETION", PRICE_PER_1K_COMPLETION_USD
            ),
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> AgentLLMConfig:
        """Build from the process ``Settings`` (single source of truth, I4).

        ``from_env()`` stays as the test fallback; production (routes/script)
        passes ``ctx.settings`` through the pipeline wiring instead.
        """

        def override(value: str | None) -> str | None:
            return value if value and value.strip() else None

        def reasoning(value: str | None) -> str:
            return value if value and value.strip() else "high"

        return cls(
            default_model=settings.agent_default_model,
            model_technical=override(settings.agent_model_technical),
            model_forecast=override(settings.agent_model_forecast),
            model_macro=override(settings.agent_model_macro),
            model_trader=override(settings.agent_model_trader),
            openrouter_api_key=override(settings.openrouter_api_key),
            openrouter_base_url=settings.openrouter_base_url,
            ai_gateway_api_key=override(settings.ai_gateway_api_key)
            or override(settings.openrouter_api_key),
            ai_gateway_base_url=settings.ai_gateway_base_url,
            reasoning_effort_technical=reasoning(settings.agent_reasoning_technical),
            reasoning_effort_forecast=reasoning(settings.agent_reasoning_forecast),
            reasoning_effort_macro=reasoning(settings.agent_reasoning_macro),
            reasoning_effort_trader=reasoning(settings.agent_reasoning_trader),
            openrouter_timeout_s=settings.openrouter_timeout_s,
            prompt_version=PROMPT_VERSION,
            price_per_1k_prompt_usd=settings.llm_price_per_1k_prompt,
            price_per_1k_completion_usd=settings.llm_price_per_1k_completion,
        )

    def model_for(self, agent: str) -> str:
        """Return the effective model string for ``agent``."""
        if agent not in AGENT_NAMES:
            raise ValueError(f"Unknown agent {agent!r}; expected one of {AGENT_NAMES}")
        override: str | None = getattr(self, f"model_{agent}")
        return override or self.default_model

    def temperature_for(self, agent: str) -> float:
        """Return the effective temperature for ``agent``."""
        if agent not in AGENT_NAMES:
            raise ValueError(f"Unknown agent {agent!r}; expected one of {AGENT_NAMES}")
        value: float = getattr(self, f"temperature_{agent}")
        return value

    def reasoning_for(self, agent: str) -> str:
        """Return the effective reasoning effort for ``agent``."""
        if agent not in AGENT_NAMES:
            raise ValueError(f"Unknown agent {agent!r}; expected one of {AGENT_NAMES}")
        value: str = getattr(self, f"reasoning_effort_{agent}")
        if value not in REASONING_LEVELS:
            raise ValueError(f"Unknown reasoning effort {value!r}; expected one of {REASONING_LEVELS}")
        return value

    def cost_usd(self, model: str, prompt_tokens: int, completion_tokens: int) -> float:
        """Estimate the USD cost of one call (plan §9 cost rollup)."""
        prompt_rate, completion_rate = self.price_table.get(
            model, (self.price_per_1k_prompt_usd, self.price_per_1k_completion_usd)
        )
        return (prompt_tokens / 1000.0) * prompt_rate + (
            completion_tokens / 1000.0
        ) * completion_rate


__all__ = [
    "AGENT_NAMES",
    "AI_GATEWAY_BASE_URL",
    "DEFAULT_MODEL",
    "OPENROUTER_BASE_URL",
    "OPENROUTER_TIMEOUT_S",
    "PRICE_PER_1K_COMPLETION_USD",
    "PRICE_PER_1K_PROMPT_USD",
    "PROMPT_VERSION",
    "REASONING_LEVELS",
    "AgentLLMConfig",
]
