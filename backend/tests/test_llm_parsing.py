"""Strict-parsing fixtures per agent schema (plan §12 LLM-parsing row)."""

import json

import pytest

from app.llm.parsing import (
    MacroOutput,
    MalformedResponse,
    parse_agent_output,
    parse_forecast,
    parse_macro,
    parse_technical,
    parse_trader,
)

TECHNICAL_OK = {"direction": "long", "confidence": 0.8, "rationale": "H4/H1 up, M15 dip."}
FORECAST_OK = {
    "direction": "up",
    "expected_move_pct": 0.25,
    "uncertainty": 0.3,
    "rationale": "Narrow bands, higher prints.",
}
MACRO_OK = {
    "sentiment": "neutral",
    "event_risk": "none",
    "confidence": 0.6,
    "rationale": "Quiet calendar, quiet headlines.",
}
TRADER_OK = {
    "decision": "trade",
    "direction": "long",
    "confidence": 0.7,
    "rationale": "Analysts agree.",
}
TRADER_PASS = {
    "decision": "pass",
    "direction": "none",
    "confidence": 0.4,
    "rationale": "No edge without forecast.",
}


def _fenced(payload: dict[str, object]) -> str:
    return "```json\n" + json.dumps(payload) + "\n```"


def test_technical_unfenced() -> None:
    out, dropped = parse_technical(json.dumps(TECHNICAL_OK))
    assert (out.direction, out.confidence) == ("long", 0.8)
    assert dropped == []


def test_technical_fenced() -> None:
    out, _ = parse_technical(_fenced(TECHNICAL_OK))
    assert out.direction == "long"


def test_technical_prose_wrapped() -> None:
    out, _ = parse_technical("Here is my analysis:\n" + json.dumps(TECHNICAL_OK) + "\nRegards.")
    assert out.confidence == 0.8


def test_technical_wrong_enum() -> None:
    bad = dict(TECHNICAL_OK, direction="moon")
    with pytest.raises(MalformedResponse):
        parse_technical(json.dumps(bad))


def test_technical_truncated() -> None:
    with pytest.raises(MalformedResponse):
        parse_technical('{"direction": "long", "confidence": 0.')


def test_technical_missing_field() -> None:
    bad = {key: value for key, value in TECHNICAL_OK.items() if key != "confidence"}
    with pytest.raises(MalformedResponse):
        parse_technical(json.dumps(bad))


def test_technical_confidence_out_of_range() -> None:
    with pytest.raises(MalformedResponse):
        parse_technical(json.dumps(dict(TECHNICAL_OK, confidence=1.5)))


def test_technical_unknown_fields_dropped() -> None:
    out, dropped = parse_technical(json.dumps(dict(TECHNICAL_OK, rsi=62.0, extra="x")))
    assert out.direction == "long"
    assert dropped == ["extra", "rsi"]


def test_forecast_fenced_and_valid() -> None:
    out, _ = parse_forecast(_fenced(FORECAST_OK))
    assert (out.direction, out.expected_move_pct, out.uncertainty) == ("up", 0.25, 0.3)


def test_forecast_wrong_enum() -> None:
    with pytest.raises(MalformedResponse):
        parse_forecast(json.dumps(dict(FORECAST_OK, direction="sideways")))


def test_forecast_move_out_of_range() -> None:
    with pytest.raises(MalformedResponse):
        parse_forecast(json.dumps(dict(FORECAST_OK, expected_move_pct=25.0)))


def test_forecast_truncated() -> None:
    with pytest.raises(MalformedResponse):
        parse_forecast('{"direction": "up", "expected_move_pct"')


def test_macro_unfenced_and_prose_wrapped() -> None:
    out, _ = parse_macro("Summary:\n" + json.dumps(MACRO_OK) + "\nDone.")
    assert (out.sentiment, out.event_risk) == ("neutral", "none")


def test_macro_wrong_enum() -> None:
    with pytest.raises(MalformedResponse):
        parse_macro(json.dumps(dict(MACRO_OK, event_risk="extreme")))


def test_macro_truncated() -> None:
    with pytest.raises(MalformedResponse):
        parse_macro('{"sentiment": "neutral", "event_risk": "no')


def test_trader_trade_and_pass() -> None:
    out, dropped = parse_trader(_fenced(TRADER_OK))
    assert (out.decision, out.direction, out.confidence) == ("trade", "long", 0.7)
    assert dropped == []
    # Legacy price fields are stripped, never parsed: the engine owns levels.
    legacy, dropped_legacy = parse_trader(
        json.dumps(dict(TRADER_OK, entry=2650.0, sl=2645.0, tp=2660.0))
    )
    assert (legacy.decision, legacy.direction) == ("trade", "long")
    assert dropped_legacy == ["entry", "sl", "tp"]
    passed, _ = parse_trader(json.dumps(TRADER_PASS))
    assert (passed.decision, passed.direction) == ("pass", "none")


def test_trader_wrong_enum() -> None:
    with pytest.raises(MalformedResponse):
        parse_trader(json.dumps(dict(TRADER_OK, decision="maybe")))


def test_trader_trade_missing_confidence() -> None:
    bad = {key: value for key, value in TRADER_OK.items() if key != "confidence"}
    with pytest.raises(MalformedResponse):
        parse_trader(json.dumps(bad))


def test_trader_trade_without_direction() -> None:
    with pytest.raises(MalformedResponse):
        parse_trader(json.dumps(dict(TRADER_OK, direction="none")))


def test_trader_truncated() -> None:
    with pytest.raises(MalformedResponse):
        parse_trader('{"decision": "trade", "direction": "long", "entry": 26')


def test_trader_prose_not_json() -> None:
    with pytest.raises(MalformedResponse):
        parse_trader("I think we should buy gold here, stop below support.")


def test_rationale_too_long_is_truncated_not_rejected() -> None:
    out, _ = parse_technical(json.dumps(dict(TECHNICAL_OK, rationale="x" * 501)))
    assert out.direction == "long"
    assert len(out.rationale) == 500


def test_parse_agent_output_dispatch() -> None:
    out, _ = parse_agent_output("macro", json.dumps(MACRO_OK))
    assert isinstance(out, MacroOutput)
    assert out.sentiment == "neutral"
    with pytest.raises(ValueError):
        parse_agent_output("risk", "{}")


def test_malformed_carries_agent_and_preview() -> None:
    with pytest.raises(MalformedResponse) as excinfo:
        parse_forecast("not json at all")
    assert excinfo.value.agent == "forecast"
    assert "not json" in excinfo.value.raw_preview
