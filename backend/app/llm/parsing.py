"""Strict JSON extraction + validation of LLM agent outputs (plan §7.3).

Rules: strip code fences, locate the JSON object, parse, validate against the
agent schema. Unknown fields are dropped (and returned separately for logging);
missing, mistyped, out-of-range, or wrong-enum fields raise ``MalformedResponse``.
Truncated/unparseable bodies also raise ``MalformedResponse`` — never a raw
``json.JSONDecodeError``. Pure module: no network, no settings access.
"""

import json
import logging
from dataclasses import dataclass

from app.llm.prompts import MAX_RATIONALE_LEN

logger = logging.getLogger(__name__)

TECHNICAL_DIRECTIONS = ("long", "short", "neutral")
FORECAST_DIRECTIONS = ("up", "down", "flat")
MACRO_SENTIMENTS = ("bullish", "bearish", "neutral")
MACRO_EVENT_RISK = ("high", "low", "none")
TRADER_DECISIONS = ("trade", "pass")
TRADER_DIRECTIONS = ("long", "short", "none")

AGENT_NAMES = ("technical", "forecast", "macro", "trader")

#: S3: the LLM is an untrusted third party — cap the raw body held for
#: brace-span parsing (rationales are ≤500 chars; 16 KB is generous headroom).
MAX_LLM_RAW_CHARS = 16_384


class MalformedResponse(ValueError):  # noqa: N818 -- plan-pinned name (§7.1)
    """Typed error for any LLM body that fails strict parsing.

    Attributes mirror what the pipeline needs for safe downgrade (§8.4):
    which agent, why it failed, and the raw body preview (capped).
    """

    def __init__(self, agent: str, reason: str, raw_preview: str = "") -> None:
        super().__init__(f"Malformed {agent} response: {reason}")
        self.agent = agent
        self.reason = reason
        self.raw_preview = raw_preview[:200]


@dataclass(frozen=True)
class TechnicalOutput:
    direction: str
    confidence: float
    rationale: str


@dataclass(frozen=True)
class ForecastOutput:
    direction: str
    expected_move_pct: float
    uncertainty: float
    rationale: str


@dataclass(frozen=True)
class MacroOutput:
    sentiment: str
    event_risk: str
    confidence: float
    rationale: str


@dataclass(frozen=True)
class TraderOutput:
    decision: str
    direction: str
    entry: float | None
    sl: float | None
    tp: float | None
    confidence: float
    rationale: str


def _strip_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        lines = lines[1:]  # drop opening fence (``` or ```json)
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines)
    return text.strip()


def _extract_object(text: str, agent: str, raw: str) -> dict[str, object]:
    """Find and parse the single JSON object in ``text``."""
    if len(raw) > MAX_LLM_RAW_CHARS:
        raise MalformedResponse(
            agent, f"response exceeds {MAX_LLM_RAW_CHARS} chars", raw[:200]
        )
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < 0 or end <= start:
        raise MalformedResponse(agent, "no JSON object found", raw)
    candidate = text[start : end + 1]
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise MalformedResponse(agent, f"invalid JSON: {exc}", raw) from exc
    if not isinstance(parsed, dict):
        raise MalformedResponse(agent, "top-level JSON is not an object", raw)
    return parsed


def _split_known(
    agent: str, raw: str, parsed: dict[str, object], known: set[str]
) -> tuple[dict[str, object], list[str]]:
    unknown = sorted(key for key in parsed if key not in known)
    if unknown:
        logger.warning(
            "llm.parse dropped unknown fields", extra={"agent": agent, "fields": unknown}
        )
    return {key: parsed[key] for key in known if key in parsed}, unknown


def _require_enum(
    fields: dict[str, object], agent: str, raw: str, name: str, allowed: tuple[str, ...]
) -> str:
    value = fields.get(name)
    if value not in allowed:
        raise MalformedResponse(agent, f"{name!r} must be one of {allowed}, got {value!r}", raw)
    assert isinstance(value, str)
    return value


def _require_number(
    fields: dict[str, object], agent: str, raw: str, name: str, low: float, high: float
) -> float:
    value = fields.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MalformedResponse(agent, f"{name!r} must be a number, got {value!r}", raw)
    result = float(value)
    if not (low <= result <= high):
        raise MalformedResponse(agent, f"{name!r} out of range [{low}, {high}]: {result}", raw)
    return result


def _require_rationale(fields: dict[str, object], agent: str, raw: str) -> str:
    value = fields.get("rationale")
    if not isinstance(value, str) or not value.strip():
        raise MalformedResponse(agent, "'rationale' must be a non-empty string", raw)
    if len(value) > MAX_RATIONALE_LEN:
        raise MalformedResponse(agent, f"'rationale' exceeds {MAX_RATIONALE_LEN} chars", raw)
    return value


def parse_technical(raw: str) -> tuple[TechnicalOutput, list[str]]:
    """Parse a Technical agent body. Returns ``(output, dropped_fields)``."""
    agent = "technical"
    fields, dropped = _split_known(
        agent,
        raw,
        _extract_object(_strip_fences(raw), agent, raw),
        {"direction", "confidence", "rationale"},
    )
    return (
        TechnicalOutput(
            direction=_require_enum(fields, agent, raw, "direction", TECHNICAL_DIRECTIONS),
            confidence=_require_number(fields, agent, raw, "confidence", 0.0, 1.0),
            rationale=_require_rationale(fields, agent, raw),
        ),
        dropped,
    )


def parse_forecast(raw: str) -> tuple[ForecastOutput, list[str]]:
    """Parse a Forecast agent body. Returns ``(output, dropped_fields)``."""
    agent = "forecast"
    fields, dropped = _split_known(
        agent,
        raw,
        _extract_object(_strip_fences(raw), agent, raw),
        {"direction", "expected_move_pct", "uncertainty", "rationale"},
    )
    return (
        ForecastOutput(
            direction=_require_enum(fields, agent, raw, "direction", FORECAST_DIRECTIONS),
            expected_move_pct=_require_number(fields, agent, raw, "expected_move_pct", -10.0, 10.0),
            uncertainty=_require_number(fields, agent, raw, "uncertainty", 0.0, 1.0),
            rationale=_require_rationale(fields, agent, raw),
        ),
        dropped,
    )


def parse_macro(raw: str) -> tuple[MacroOutput, list[str]]:
    """Parse a Macro agent body. Returns ``(output, dropped_fields)``."""
    agent = "macro"
    fields, dropped = _split_known(
        agent,
        raw,
        _extract_object(_strip_fences(raw), agent, raw),
        {"sentiment", "event_risk", "confidence", "rationale"},
    )
    return (
        MacroOutput(
            sentiment=_require_enum(fields, agent, raw, "sentiment", MACRO_SENTIMENTS),
            event_risk=_require_enum(fields, agent, raw, "event_risk", MACRO_EVENT_RISK),
            confidence=_require_number(fields, agent, raw, "confidence", 0.0, 1.0),
            rationale=_require_rationale(fields, agent, raw),
        ),
        dropped,
    )


def _optional_price(fields: dict[str, object], agent: str, raw: str, name: str) -> float | None:
    value = fields.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MalformedResponse(agent, f"{name!r} must be a number, got {value!r}", raw)
    result = float(value)
    if result <= 0:
        raise MalformedResponse(agent, f"{name!r} must be positive, got {result}", raw)
    return result


def parse_trader(raw: str) -> tuple[TraderOutput, list[str]]:
    """Parse a Trader agent body. Returns ``(output, dropped_fields)``."""
    agent = "trader"
    fields, dropped = _split_known(
        agent,
        raw,
        _extract_object(_strip_fences(raw), agent, raw),
        {"decision", "direction", "entry", "sl", "tp", "confidence", "rationale"},
    )
    decision = _require_enum(fields, agent, raw, "decision", TRADER_DECISIONS)
    direction = _require_enum(fields, agent, raw, "direction", TRADER_DIRECTIONS)
    entry = _optional_price(fields, agent, raw, "entry")
    sl = _optional_price(fields, agent, raw, "sl")
    tp = _optional_price(fields, agent, raw, "tp")
    if decision == "trade":
        if direction == "none":
            raise MalformedResponse(agent, "trade decision requires a long/short direction", raw)
        if entry is None or sl is None or tp is None:
            raise MalformedResponse(agent, "trade decision requires entry/sl/tp", raw)
    return (
        TraderOutput(
            decision=decision,
            direction=direction,
            entry=entry,
            sl=sl,
            tp=tp,
            confidence=_require_number(fields, agent, raw, "confidence", 0.0, 1.0),
            rationale=_require_rationale(fields, agent, raw),
        ),
        dropped,
    )


_PARSE_FNS = {
    "technical": parse_technical,
    "forecast": parse_forecast,
    "macro": parse_macro,
    "trader": parse_trader,
}


def parse_agent_output(agent: str, raw: str) -> tuple[object, list[str]]:
    """Dispatch to the per-agent parser by name."""
    try:
        parse_fn = _PARSE_FNS[agent]
    except KeyError:
        raise ValueError(f"Unknown agent {agent!r}; expected one of {AGENT_NAMES}") from None
    return parse_fn(raw)


__all__ = [
    "AGENT_NAMES",
    "FORECAST_DIRECTIONS",
    "MACRO_EVENT_RISK",
    "MACRO_SENTIMENTS",
    "MAX_LLM_RAW_CHARS",
    "TECHNICAL_DIRECTIONS",
    "TRADER_DECISIONS",
    "TRADER_DIRECTIONS",
    "ForecastOutput",
    "MacroOutput",
    "MalformedResponse",
    "TechnicalOutput",
    "TraderOutput",
    "parse_agent_output",
    "parse_forecast",
    "parse_macro",
    "parse_technical",
    "parse_trader",
]
