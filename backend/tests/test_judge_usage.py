"""The exit-judge audit row must carry enough context to argue about one call."""

from __future__ import annotations

from app.db.models import LlmUsageDoc


def _judge_doc(**overrides: object) -> LlmUsageDoc:
    fields: dict[str, object] = {
        "runId": "838612173",
        "agent": "exit_judge",
        "model": "typesafe-ai/jev-1.14.0",
        "promptVersion": "exit-judge-v1",
        "promptTokens": 1200,
        "completionTokens": 0,
        "totalTokens": 1200,
        "costUsd": 0.0012,
        "costSource": "gateway",
        "generationId": None,
        "latencyMs": 240.0,
        "timestamp": 1792598401000,
        "outcome": "close:close_now",
        "detail": {
            "rNow": -0.62,
            "barsHeld": 9,
            "holdProbability": 0.31,
            "closeProbability": 0.72,
            "stateHash": "9f2c1d4e",
            "state": {"r_mae_r": -0.8, "recent_bars": [{"t": 1792598400, "c": 4138.14}]},
        },
    }
    fields.update(overrides)
    return LlmUsageDoc(**fields)  # type: ignore[arg-type]


def test_detail_survives_the_alias_dump() -> None:
    dumped = _judge_doc().model_dump(by_alias=True)
    assert dumped["detail"]["rNow"] == -0.62
    assert dumped["detail"]["state"]["recent_bars"][0]["c"] == 4138.14
    assert dumped["outcome"] == "close:close_now"


def test_legacy_row_without_detail_still_validates() -> None:
    """Every pre-existing llm_usage document lacks ``detail``; reads must not break."""
    dumped = _judge_doc().model_dump(by_alias=True)
    dumped.pop("detail")
    restored = LlmUsageDoc.model_validate(dumped)
    assert restored.detail is None
    assert restored.model == "typesafe-ai/jev-1.14.0"


def test_detail_is_optional_and_defaults_to_none() -> None:
    assert _judge_doc(detail=None).detail is None
