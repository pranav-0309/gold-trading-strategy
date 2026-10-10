"""Versioned prompt templates for the four LLM agents (plan §7.2).

Each builder returns a ``(system, user)`` pair. The prose must not widen the
JSON schema documented in the builder docstring — ``parsing.py`` validates
strictly against these exact field names, enums, and ranges. ``PROMPT_VERSION``
is stored on every ``agent_logs`` step; bump it only by deliberate edit.
"""

from collections.abc import Mapping

from app.llm.config import PROMPT_VERSION

MAX_RATIONALE_LEN = 500

TECHNICAL_SYSTEM = """You are the Technical Analyst in an XAU/USD day-trading pipeline.
You receive frozen indicator snapshots (EMA/RSI/ATR, H4/H1/M15 structure, key levels).
Reply with a single JSON object and nothing else — no fences, no prose."""

FORECAST_SYSTEM = """You are the Forecast Interpreter in an XAU/USD day-trading pipeline.
You receive a TimesFM point forecast with quantile bands over a 12-bar M15 horizon.
Judge conviction from the computed spreads in the summary: wider bands mean lower
conviction, so say so when they are wide. The detector's H4 bias is given in the
prompt: if the forecast contradicts that bias, say so explicitly and justify it.
Your "uncertainty" value is advisory only: it may be replaced downstream by a
computed band-width percentile of this model's own recent forecasts, so do not
stake your rationale on it. You have a calculator tool calculate_expected_move_pct.
You MUST call it once with {"last_close": <XAU last from summary>, "point_last":
<last X point value>} before answering. Use its returned expected_move_pct
verbatim in your final JSON. Do not compute the percentage yourself.
Reply with a single JSON object and nothing else — no fences, no prose."""

MACRO_SYSTEM = """You are the Macro/News Analyst in an XAU/USD day-trading pipeline.
You receive the calendar status (blocked windows, next high-impact USD event) and
cached gold/USD headlines. Empty or stale inputs are valid: report them explicitly.
You have live web-search tools. Use them before answering:
1. Call web_search_advanced_exa 1-2 times with queries like
'gold price Fed decision', 'XAU/USD outlook', 'US dollar index'.
Always set includeDomains to the provided list and maxAgeHours <= 48.
2. Then call web_fetch_exa once with the top 2-3 URLs to read full
article bodies.
3. Currents headlines + calendar in the prompt are FALLBACK context
(may be stale). Prefer what you fetched via tools when they conflict.
4. If every tool returns error:, say so in rationale and answer from
fallback context.
5. Finish with the single JSON object only.
Reply with a single JSON object and nothing else — no fences, no prose."""

TRADER_SYSTEM = """You are the Trader/Synthesis agent in an XAU/USD day-trading pipeline.
You receive the three analyst outputs plus trigger price and ATR. Your role is
VETO-ONLY/FILTER-ONLY: you may pass (abstain) or raise an objection, but you never
originate a trade and never choose direction, entry, sl, tp, or lots. All of those
come from the code-owned decision rule of record (the deterministic fixed-fusion
rule of app/agents/fusion.py: the detector-bias direction must be agreed by >=2 of
{technical, macro} and the forecast must not contradict it). Your "trade" output
is a non-binding concurrence your rationale may explain; only your "pass" has real
force downstream (it vetoes a fused trade). This veto-only role applies to the
LLM-bearing methods (multi_agent/fixed_fusion); under the shipped detector_only
default no trader LLM runs at all. Never invent a fusion policy, never weigh
evidence against "your bar" — the bar lives in code, not in this prompt.
Reply with a single JSON object and nothing else — no fences, no prose."""

# Narrow output schemas, mirrored by parsing.py validators.
TECHNICAL_SCHEMA = {
    "direction": ["long", "short", "neutral"],
    "confidence": "float in [0, 1]",
    "rationale": f"string, max {MAX_RATIONALE_LEN} chars",
}

FORECAST_SCHEMA = {
    "direction": ["up", "down", "flat"],
    "expected_move_pct": "float in [-10, 10]",
    "uncertainty": "float in [0, 1]",
    "rationale": f"string, max {MAX_RATIONALE_LEN} chars",
}

MACRO_SCHEMA = {
    "sentiment": ["bullish", "bearish", "neutral"],
    "event_risk": ["high", "low", "none"],
    "confidence": "float in [0, 1]",
    "rationale": f"string, max {MAX_RATIONALE_LEN} chars",
}

TRADER_SCHEMA = {
    "decision": ["trade", "pass"],
    "direction": ["long", "short", "none"],
    "confidence": "float in [0, 1]",
    "rationale": f"string, max {MAX_RATIONALE_LEN} chars",
}


def build_macro_tool_hint(domains: tuple[str, ...], max_age_hours: int) -> str:
    """Return the Exa tool defaults hint for the Macro agent prompt."""
    return (
        f"Exa tool defaults: includeDomains=[{', '.join(domains)}], "
        f"maxAgeHours={max_age_hours}. Prefer web_search_advanced_exa; "
        "fetch top URLs with web_fetch_exa."
    )


def _schema_block(schema: Mapping[str, object]) -> str:
    lines = ["Output JSON schema (exact keys, no extras): {"]
    for key, desc in schema.items():
        lines.append(f'  "{key}": <{desc}>,')
    lines.append("}")
    return "\n".join(lines)


def build_technical_prompt(indicators: str) -> tuple[str, str]:
    """Build the Technical agent prompt.

    Output: ``{"direction": long|short|neutral, "confidence": 0..1,
    "rationale": str ≤500}``.
    """
    user = (
        f"{_schema_block(TECHNICAL_SCHEMA)}\n"
        f"Indicator snapshot (frozen at setup time):\n{indicators}"
    )
    return TECHNICAL_SYSTEM, user


def build_forecast_prompt(forecast_summary: str, *, bias: str | None = None) -> tuple[str, str]:
    """Build the Forecast agent prompt.

    ``bias`` is the detector's H4 bias (``bullish``/``bearish``/``neutral``;
    ``long``/``short`` accepted as aliases). When provided it is surfaced as a
    concise user-prompt line so the system instruction to flag a contrary
    forecast is actionable; omitted (``None``) the prompt is unchanged.

    Output: ``{"direction": up|down|flat, "expected_move_pct": -10..10,
    "uncertainty": 0..1, "rationale": str ≤500}``.
    """
    bias_line = f"Detector H4 bias: {bias}.\n" if bias else ""
    user = (
        f"{_schema_block(FORECAST_SCHEMA)}\n"
        f"{bias_line}"
        f"TimesFM forecast summary (point + 0.10/0.50/0.90 bands, 12 M15 bars):\n"
        f"{forecast_summary}"
    )
    return FORECAST_SYSTEM, user


def build_macro_prompt(calendar_status: str, headlines: str) -> tuple[str, str]:
    """Build the Macro agent prompt.

    Output: ``{"sentiment": bullish|bearish|neutral, "event_risk": high|low|none,
    "confidence": 0..1, "rationale": str ≤500}``.
    """
    user = (
        f"{_schema_block(MACRO_SCHEMA)}\n"
        f"Calendar status:\n{calendar_status}\n"
        f"Headlines (may be empty/stale — report as such):\n{headlines}"
    )
    return MACRO_SYSTEM, user


def build_trader_prompt(
    technical: str, forecast: str, macro: str, trigger_price: float, atr: float
) -> tuple[str, str]:
    """Build the Trader agent prompt.

    Veto-only/filter-only by Phase 6 (roadmap 6.4): the trader names no direction
    of its own and sets no levels — a ``trade`` verdict is a non-binding
    concurrence, ``pass`` is the veto the code-owned fusion rule honors. The
    decision rule of record is :mod:`app.agents.fusion` (deterministic
    fixed-fusion); this prompt must never invite the LLM to invent one.

    Output: ``{"decision": trade|pass, "direction": long|short|none,
    "confidence": 0..1, "rationale": str ≤500}``. Trigger price and ATR are
    context only — the engine computes entry/sl/tp deterministically.
    """
    user = (
        f"{_schema_block(TRADER_SCHEMA)}\n"
        f"Technical output:\n{technical}\n"
        f"Forecast output:\n{forecast}\n"
        f"Macro output:\n{macro}\n"
        f"Context only (engine computes levels): Trigger price: {trigger_price}, ATR: {atr}"
    )
    return TRADER_SYSTEM, user


__all__ = [
    "FORECAST_SCHEMA",
    "FORECAST_SYSTEM",
    "MACRO_SCHEMA",
    "MACRO_SYSTEM",
    "MAX_RATIONALE_LEN",
    "TECHNICAL_SCHEMA",
    "TECHNICAL_SYSTEM",
    "TRADER_SCHEMA",
    "TRADER_SYSTEM",
    "PROMPT_VERSION",
    "build_forecast_prompt",
    "build_macro_prompt",
    "build_macro_tool_hint",
    "build_technical_prompt",
    "build_trader_prompt",
]
