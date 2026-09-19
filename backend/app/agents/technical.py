"""Technical Agent node: deterministic prep + LLM synthesis (plan §8.2).

Indicator prep reuses the shared Phase 3 functions (``strategy/indicators.py``
+ ``levels.py``) — the agent never recomputes indicators its own way. The
frozen summary string is the LLM's only input; strict parsing validates the
reply. Any LLM/parse failure maps to an ``unavailable`` slot with an error
code so the Trader can proceed on the remaining analysts (§8.4).
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from typing import Any

from app.agents.state import AnalystResult, BarBundle, LLMClient, StepRecord, now_ms, sha256_hex
from app.broker.base import Bar
from app.llm.client import LLMError
from app.llm.config import AgentLLMConfig
from app.llm.parsing import MalformedResponse, parse_technical
from app.llm.prompts import build_technical_prompt
from app.strategy import indicators, levels


def _env_int(name: str, default: int) -> int:
    """Strict int parsing: ``"60.9"`` is rejected (no silent truncation)."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class TechnicalConfig:
    """Indicator-prep knobs; env overrides per the Wave A pattern."""

    ema_fast: int = 20
    ema_slow: int = 50
    rsi_period: int = 14
    atr_period: int = 14
    level_lookback: int = 60
    round_step: float = 10.0

    @classmethod
    def from_env(cls) -> TechnicalConfig:
        """Build from ``TECHNICAL_*`` env vars, falling back to plan defaults."""
        return cls(
            ema_fast=_env_int("TECHNICAL_EMA_FAST", 20),
            ema_slow=_env_int("TECHNICAL_EMA_SLOW", 50),
            rsi_period=_env_int("TECHNICAL_RSI_PERIOD", 14),
            atr_period=_env_int("TECHNICAL_ATR_PERIOD", 14),
            level_lookback=_env_int("TECHNICAL_LEVEL_LOOKBACK", 60),
            round_step=_env_float("TECHNICAL_ROUND_STEP", 10.0),
        )


def _closes(bars: tuple[Bar, ...]) -> list[float]:
    return [bar.close for bar in bars]


def build_technical_summary(bars: BarBundle, config: TechnicalConfig) -> str:
    """Render the frozen indicator snapshot the LLM reasons over (pure).

    Short series never raise: the offending section reports
    ``insufficient-data`` so the transcript stays explicit about what the
    analyst actually saw.
    """
    lines = [f"H4 bars: {len(bars.h4)}, H1 bars: {len(bars.h1)}, M15 bars: {len(bars.m15)}."]
    try:
        fast = indicators.ema(_closes(bars.h4), config.ema_fast)
        slow = indicators.ema(_closes(bars.h4), config.ema_slow)
        lines.append(f"H4 EMA{config.ema_fast}={fast[-1]:.2f} EMA{config.ema_slow}={slow[-1]:.2f}.")
    except ValueError as exc:
        lines.append(f"H4 EMA insufficient-data ({exc}).")
    try:
        atr_m15 = indicators.atr(list(bars.m15), config.atr_period)
        lines.append(f"M15 ATR{config.atr_period}={atr_m15[-1]:.2f}.")
    except ValueError as exc:
        lines.append(f"M15 ATR insufficient-data ({exc}).")
    try:
        rsi_m15 = indicators.rsi(_closes(bars.m15), config.rsi_period)
        lines.append(f"M15 RSI{config.rsi_period}={rsi_m15[-1]:.1f}.")
    except ValueError as exc:
        lines.append(f"M15 RSI insufficient-data ({exc}).")
    try:
        found = levels.find_levels(
            list(bars.h1), lookback=config.level_lookback, round_step=config.round_step
        )
        preview = ", ".join(f"{lvl:.1f}" for lvl in found[:12])
        lines.append(f"H1 levels ({len(found)}): {preview or 'none'}.")
    except ValueError as exc:
        lines.append(f"H1 levels insufficient-data ({exc}).")
    if bars.m15:
        last = bars.m15[-1]
        lines.append(f"M15 trigger close={last.close:.2f} (H={last.high:.2f} L={last.low:.2f}).")
    return "\n".join(lines)


def _unavailable(
    user: str, model: str, prompt_version: str, error_code: str, detail: str
) -> AnalystResult:
    return AnalystResult(
        output=None,
        error_code=error_code,
        step=StepRecord(
            agent="technical",
            input_hash=sha256_hex(user),
            output={"error": detail},
            model=model,
            prompt_version=prompt_version,
            latency_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            cost_usd=0.0,
            error_code=error_code,
            timestamp_ms=now_ms(),
        ),
    )


async def run_technical(
    bars: BarBundle,
    llm: LLMClient,
    llm_config: AgentLLMConfig,
    config: TechnicalConfig | None = None,
) -> AnalystResult:
    """Run the Technical node: prep indicators, synthesise via LLM, parse strictly."""
    resolved = config if config is not None else TechnicalConfig()
    summary = build_technical_summary(bars, resolved)
    system, user = build_technical_prompt(summary)
    model = llm_config.model_for("technical")
    try:
        result = await llm.chat_json("technical", system, user)
    except LLMError as exc:
        return _unavailable(user, model, llm_config.prompt_version, exc.code, str(exc))
    except Exception as exc:  # noqa: BLE001 -- transport surprises degrade, never leak
        return _unavailable(user, model, llm_config.prompt_version, "transport-error", str(exc))
    try:
        output, _dropped = parse_technical(result.raw)
    except MalformedResponse as exc:
        return _unavailable(user, result.model, llm_config.prompt_version, "malformed", str(exc))
    payload: dict[str, Any] = asdict(output)
    return AnalystResult(
        output=output,
        error_code=None,
        step=StepRecord(
            agent="technical",
            input_hash=sha256_hex(user),
            output=payload,
            model=result.model,
            prompt_version=llm_config.prompt_version,
            latency_ms=result.latency_ms,
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
            cost_usd=llm_config.cost_usd(
                result.model, result.prompt_tokens, result.completion_tokens
            ),
            error_code=None,
            timestamp_ms=now_ms(),
            cost_usd_actual=getattr(result, "cost_usd_actual", None),
            cost_source=getattr(result, "cost_source", "missing"),
            generation_id=getattr(result, "generation_id", None),
        ),
    )


__all__ = ["TechnicalConfig", "build_technical_summary", "run_technical"]
