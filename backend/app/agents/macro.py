"""Macro/News Agent node: calendar status + headline sentiment (plan §8.2).

Empty or stale inputs are valid inputs with explicit flags (§6): the node
reports them, never blocks on them. LLM/parse failures map to an
``unavailable`` slot so the Trader can proceed on technicals + forecast only.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from app.agents.state import AnalystResult, LLMClient, StepRecord, now_ms, sha256_hex
from app.llm.client import LLMError
from app.llm.config import AgentLLMConfig
from app.llm.parsing import MalformedResponse, parse_macro
from app.llm.prompts import build_macro_prompt
from app.news.currents import Headline, NewsResult
from app.news.windows import CalendarSnapshot
from app.timeutil import as_utc


def _env_int(name: str, default: int) -> int:
    """Strict int parsing: ``"20.9"`` is rejected (no silent truncation)."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class MacroConfig:
    """Macro-node knobs; env overrides per the Wave A pattern."""

    max_headlines: int = 20

    @classmethod
    def from_env(cls) -> MacroConfig:
        """Build from ``MACRO_*`` env vars, falling back to plan defaults."""
        return cls(max_headlines=_env_int("MACRO_MAX_HEADLINES", 20))


def build_calendar_status(calendar: CalendarSnapshot, now: datetime) -> str:
    """Render the calendar snapshot for the prompt (pure)."""
    now_utc = as_utc(now)
    if calendar.as_of is not None:
        as_of = as_utc(calendar.as_of)
        age_h = max(0.0, (now_utc - as_of).total_seconds() / 3600.0)
        age = f"{age_h:.1f}h old"
    else:
        age = "unknown age (never fetched)"
    reasons = "; ".join(w.reason for w in calendar.windows[:6])
    return (
        f"blocked windows: {len(calendar.windows)} ({reasons or 'none'}). "
        f"calendar stale: {calendar.calendar_stale} "
        f"({calendar.degraded_reason or 'fresh'}; asOf {age}; events seen: {calendar.event_count})."
    )


def build_headlines_text(news: NewsResult, max_headlines: int = 20) -> str:
    """Render cached headlines for the prompt; empty is a valid input (pure)."""
    if not news.headlines:
        return "No fresh headlines (empty cache-or-empty fetch; proceed without them)."
    picked: tuple[Headline, ...] = news.headlines[: max(0, max_headlines)]
    lines = [
        f"- {headline.title} [{headline.source_name or 'unknown source'}]".strip()
        for headline in picked
    ]
    suffix = f"degraded={news.degraded} ({news.degraded_reason or 'live/fresh cache'})."
    return "\n".join(lines) + f"\n{suffix}"


def _unavailable(
    user: str, model: str, prompt_version: str, error_code: str, detail: str
) -> AnalystResult:
    return AnalystResult(
        output=None,
        error_code=error_code,
        step=StepRecord(
            agent="macro",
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


async def run_macro(
    calendar: CalendarSnapshot,
    news: NewsResult,
    llm: LLMClient,
    llm_config: AgentLLMConfig,
    config: MacroConfig | None = None,
    *,
    now: datetime | None = None,
) -> AnalystResult:
    """Run the Macro node over an injected calendar snapshot + headlines."""
    resolved = config if config is not None else MacroConfig()
    moment = now if now is not None else datetime.now(UTC)
    calendar_status = build_calendar_status(calendar, moment)
    headlines = build_headlines_text(news, resolved.max_headlines)
    system, user = build_macro_prompt(calendar_status, headlines)
    model = llm_config.model_for("macro")
    try:
        result = await llm.chat_json("macro", system, user)
    except LLMError as exc:
        return _unavailable(user, model, llm_config.prompt_version, exc.code, str(exc))
    except Exception as exc:  # noqa: BLE001 -- transport surprises degrade, never leak
        return _unavailable(user, model, llm_config.prompt_version, "transport-error", str(exc))
    try:
        output, _dropped = parse_macro(result.raw)
    except MalformedResponse as exc:
        return _unavailable(user, result.model, llm_config.prompt_version, "malformed", str(exc))
    payload: dict[str, Any] = asdict(output)
    return AnalystResult(
        output=output,
        error_code=None,
        step=StepRecord(
            agent="macro",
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
        ),
    )


__all__ = ["MacroConfig", "build_calendar_status", "build_headlines_text", "run_macro"]
