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
Wide bands mean low conviction: say so. A confident forecast alone never overrides
a contrary H4 bias without an explicit justification.
Reply with a single JSON object and nothing else — no fences, no prose."""

MACRO_SYSTEM = """You are the Macro/News Analyst in an XAU/USD day-trading pipeline.
You receive the calendar status (blocked windows, next high-impact USD event) and
cached gold/USD headlines. Empty or stale inputs are valid: report them explicitly.
Reply with a single JSON object and nothing else — no fences, no prose."""

TRADER_SYSTEM = """You are the Trader/Synthesis agent in an XAU/USD day-trading pipeline.
You receive the three analyst outputs plus trigger price and ATR. Propose a trade
only when the evidence clears the bar; otherwise pass. SL = ATR × multiplier,
TP = SL × R:R using the supplied constants — never invent your own sizing; lots
are set downstream by the Risk engine, not by you.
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
    "entry": "float (required when decision=trade)",
    "sl": "float (required when decision=trade)",
    "tp": "float (required when decision=trade)",
    "confidence": "float in [0, 1]",
    "rationale": f"string, max {MAX_RATIONALE_LEN} chars",
}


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


def build_forecast_prompt(forecast_summary: str) -> tuple[str, str]:
    """Build the Forecast agent prompt.

    Output: ``{"direction": up|down|flat, "expected_move_pct": -10..10,
    "uncertainty": 0..1, "rationale": str ≤500}``.
    """
    user = (
        f"{_schema_block(FORECAST_SCHEMA)}\n"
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

    Output: ``{"decision": trade|pass, "direction": long|short|none,
    "entry"/"sl"/"tp": floats when trade, "confidence": 0..1,
    "rationale": str ≤500}``.
    """
    user = (
        f"{_schema_block(TRADER_SCHEMA)}\n"
        f"Technical output:\n{technical}\n"
        f"Forecast output:\n{forecast}\n"
        f"Macro output:\n{macro}\n"
        f"Trigger price: {trigger_price}, ATR: {atr}"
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
    "build_technical_prompt",
    "build_trader_prompt",
]
