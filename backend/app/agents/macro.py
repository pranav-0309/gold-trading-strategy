"""Macro/News Agent node: calendar status + headline sentiment (plan §8.2).

Empty or stale inputs are valid inputs with explicit flags (§6): the node
reports them, never blocks on them. LLM/parse failures map to an
``unavailable`` slot so the Trader can proceed on technicals + forecast only.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from app.agents.state import AnalystResult, LLMClient, StepRecord, now_ms, sha256_hex
from app.llm.client import LLMError
from app.llm.config import AgentLLMConfig
from app.llm.parsing import MalformedResponse, parse_macro
from app.llm.prompts import build_macro_prompt, build_macro_tool_hint
from app.llm.tools import MACRO_TOOL_SPECS
from app.news.currents import Headline, NewsResult
from app.news.keywords import EXA_INCLUDE_DOMAINS
from app.news.windows import CalendarSnapshot
from app.timeutil import as_utc

if TYPE_CHECKING:
    from app.llm.client import ChatResultWithCalls
    from app.llm.tools import ToolExecutor
    from app.settings import Settings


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
    max_tool_iters: int = 4

    @classmethod
    def from_env(cls) -> MacroConfig:
        """Build from ``MACRO_*`` env vars, falling back to plan defaults."""
        return cls(
            max_headlines=_env_int("MACRO_MAX_HEADLINES", 20),
            max_tool_iters=_env_int("MACRO_MAX_TOOL_ITERS", 4),
        )

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> MacroConfig:
        """Build from ``Settings`` (Wave 2 wiring); missing attrs fall back, never raises."""
        try:
            max_tool_iters = int(getattr(settings, "macro_max_tool_iters", 4))
        except (TypeError, ValueError):
            max_tool_iters = 4
        try:
            raw_headlines = getattr(settings, "macro_max_headlines", None)
            if raw_headlines is None:
                raw_headlines = 20
            max_headlines = int(raw_headlines)
        except (TypeError, ValueError):
            max_headlines = 20
        return cls(max_headlines=max_headlines, max_tool_iters=max_tool_iters)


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
    tools: ToolExecutor | None = None,
) -> AnalystResult:
    """Run the Macro node over an injected calendar snapshot + headlines."""
    resolved = config if config is not None else MacroConfig()
    moment = now if now is not None else datetime.now(UTC)
    calendar_status = build_calendar_status(calendar, moment)
    headlines = build_headlines_text(news, resolved.max_headlines)
    system, user = build_macro_prompt(calendar_status, headlines)
    model = llm_config.model_for("macro")
    chat_with_tools = getattr(llm, "chat_with_tools", None)
    if tools is None or not callable(chat_with_tools):
        try:
            result = await llm.chat_json("macro", system, user)
        except LLMError as exc:
            return _unavailable(user, model, llm_config.prompt_version, exc.code, str(exc))
        except Exception as exc:  # noqa: BLE001 -- transport surprises degrade, never leak
            return _unavailable(user, model, llm_config.prompt_version, "transport-error", str(exc))
        try:
            output, _dropped = parse_macro(result.raw)
        except MalformedResponse as exc:
            return _unavailable(
                user, result.model, llm_config.prompt_version, "malformed", str(exc)
            )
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
                cost_usd_actual=getattr(result, "cost_usd_actual", None),
                cost_source=getattr(result, "cost_source", "missing"),
                generation_id=getattr(result, "generation_id", None),
            ),
        )
    max_age_hours = getattr(tools, "max_age_hours", None)
    if max_age_hours is None:
        nested = getattr(tools, "config", None)
        max_age_hours = getattr(nested, "max_age_hours", None)
    if max_age_hours is None:
        nested = getattr(tools, "_config", None)
        max_age_hours = getattr(nested, "max_age_hours", None)
    if not isinstance(max_age_hours, (int, float)):
        max_age_hours = 48
    tool_hint = build_macro_tool_hint(EXA_INCLUDE_DOMAINS, int(max_age_hours))
    user_with_hint = f"{user}\n{tool_hint}"
    try:
        tool_result: ChatResultWithCalls = await chat_with_tools(
            "macro",
            system,
            user_with_hint,
            tools=MACRO_TOOL_SPECS,
            execute=tools.execute,
            max_iters=resolved.max_tool_iters,
        )
    except LLMError as exc:
        return _unavailable(
            user_with_hint, model, llm_config.prompt_version, exc.code, str(exc)
        )
    except MalformedResponse as exc:
        return _unavailable(
            user_with_hint, model, llm_config.prompt_version, "malformed", str(exc)
        )
    except Exception as exc:  # noqa: BLE001 -- transport surprises degrade, never leak
        return _unavailable(
            user_with_hint, model, llm_config.prompt_version, "transport-error", str(exc)
        )
    try:
        output, _dropped = parse_macro(tool_result.raw)
    except MalformedResponse as exc:
        return _unavailable(
            user_with_hint,
            tool_result.model,
            llm_config.prompt_version,
            "malformed",
            str(exc),
        )
    records = list(getattr(tool_result, "tool_calls", ()) or ())
    tool_calls = [
        {
            "name": record.name,
            "args": record.args,
            "preview": record.result_preview,
            "latency": record.latency_ms,
        }
        for record in records
    ]
    tools_used = bool(records)
    exa_degraded = tools_used and all(
        str(record.result_preview).lstrip().startswith("error:") for record in records
    )
    payload = {
        **asdict(output),
        "tools_used": tools_used,
        "tool_calls": tool_calls,
        "exa_degraded": exa_degraded,
    }
    return AnalystResult(
        output=output,
        error_code=None,
        step=StepRecord(
            agent="macro",
            input_hash=sha256_hex(user_with_hint),
            output=payload,
            model=tool_result.model,
            prompt_version=llm_config.prompt_version,
            latency_ms=tool_result.latency_ms,
            prompt_tokens=tool_result.prompt_tokens,
            completion_tokens=tool_result.completion_tokens,
            cost_usd=llm_config.cost_usd(
                tool_result.model,
                tool_result.prompt_tokens,
                tool_result.completion_tokens,
            ),
            error_code=None,
            timestamp_ms=now_ms(),
            cost_usd_actual=getattr(tool_result, "cost_usd_actual", None),
            cost_source=getattr(tool_result, "cost_source", "missing"),
            generation_id=getattr(tool_result, "generation_id", None),
        ),
    )


__all__ = ["MacroConfig", "build_calendar_status", "build_headlines_text", "run_macro"]
