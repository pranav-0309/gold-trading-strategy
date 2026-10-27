"""Jev entry judge: HTTP answer mapping and causal pre-entry state."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app.broker.base import Bar
from app.live.exit_judge import DEFAULT_MODEL, INPUT_PRICE_PER_M
from app.session_transition.judge import (
    JevEntryJudge,
    build_entry_state,
    entry_prompt_hash,
)

GOLD = "XAUUSD-VIP"
ENTRY_TS = datetime(2026, 10, 27, 5, 30, tzinfo=UTC)
EXIT_TS = datetime(2026, 10, 27, 6, 15, tzinfo=UTC)
ENTRY_EPOCH = int(ENTRY_TS.timestamp())
M5_S = 300

Handler = Callable[[httpx.Request], httpx.Response]


def _answer(choice: str) -> dict[str, Any]:
    return {
        "model": DEFAULT_MODEL,
        "answers": {
            "direction": {
                "type": "choice",
                "choice": choice,
                "confidence": 0.61,
                "reason": "overnight range holds",
            }
        },
        "usage": {"input_tokens": 500},
    }


def _judge(handler: Handler) -> JevEntryJudge:
    return JevEntryJudge(api_key="test-key", transport=httpx.MockTransport(handler), timeout_s=0.5)


def _bar(open_time: int, close: float, *, high: float, low: float) -> Bar:
    return Bar(time=open_time, open=close - 1.0, high=high, low=low, close=close, volume=1)


def _closed_bars(count: int = 16) -> list[Bar]:
    return [
        _bar(
            ENTRY_EPOCH - M5_S * (count - index),
            1900.0 + index,
            high=1905.0 + index,
            low=1895.0 + index,
        )
        for index in range(count)
    ]


@pytest.mark.parametrize("choice", ["long", "short", "no_trade"])
async def test_answer_choice_maps_to_the_action(choice: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_answer(choice))

    decision = await _judge(handler).decide({"symbol": GOLD})

    assert decision is not None
    assert decision.action == choice
    assert decision.confidence == pytest.approx(0.61)
    assert decision.reason == "overnight range holds"
    assert decision.model == DEFAULT_MODEL
    assert decision.prompt_hash == entry_prompt_hash(DEFAULT_MODEL)
    assert decision.input_tokens == 500
    assert decision.cost_usd == pytest.approx(500 * INPUT_PRICE_PER_M / 1_000_000.0)
    assert decision.latency_ms >= 0.0


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"answers": {"direction": {"choice": "buy"}}}),
        httpx.Response(200, json={}),
        httpx.Response(200, text="not json"),
        httpx.Response(500),
    ],
    ids=["unknown-choice", "missing-answers", "malformed-json", "http-500"],
)
async def test_bad_answers_and_http_errors_return_none(response: httpx.Response) -> None:
    assert await _judge(lambda request: response).decide({"symbol": GOLD}) is None


async def test_timeout_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("too slow", request=request)

    assert await _judge(handler).decide({"symbol": GOLD}) is None


@pytest.mark.parametrize("key", [None, ""])
async def test_missing_key_returns_none_without_calling_http(key: str | None) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_answer("long"))

    judge = JevEntryJudge(api_key=key, transport=httpx.MockTransport(handler))

    assert await judge.decide({"symbol": GOLD}) is None
    assert requests == []


def test_entry_prompt_hash_covers_the_model() -> None:
    assert entry_prompt_hash("a/model") == entry_prompt_hash("a/model")
    assert len(entry_prompt_hash("a/model")) == 16
    assert entry_prompt_hash("a/model") != entry_prompt_hash("b/model")


def test_build_entry_state_ignores_forming_and_future_bars() -> None:
    bars = _closed_bars() + [
        _bar(ENTRY_EPOCH, 9999.0, high=9999.0, low=1.0),  # forming
        _bar(ENTRY_EPOCH + M5_S, 9999.0, high=9999.0, low=1.0),  # future
    ]

    state = build_entry_state(
        symbol=GOLD,
        bars_m5=bars,
        atr=2.0,
        mid=1915.0,
        entry_ts_utc=ENTRY_TS,
        exit_ts_utc=EXIT_TS,
    )

    assert [bar["t"] for bar in state["recent_bars"]] == [
        ENTRY_EPOCH - M5_S * (12 - index) for index in range(12)
    ]
    assert state["recent_bars"][-1]["t"] == ENTRY_EPOCH - M5_S
    assert state["range_high"] == pytest.approx(1920.0)
    assert state["range_low"] == pytest.approx(1895.0)
    assert state["range_position"] == pytest.approx(0.8)
    assert state["net_change"] == pytest.approx(15.0)
    assert state["ret_1h"] == pytest.approx(12.0)
    assert state["ret_4h"] is None
    assert state["minutes_to_exit"] == 45
    assert state["day_of_week"] == "Tuesday"
    assert state["atr_pct_of_price"] == pytest.approx(2.0 / 1915.0)


def test_build_entry_state_with_no_bars_keeps_the_documented_keys() -> None:
    state = build_entry_state(
        symbol=GOLD,
        bars_m5=[],
        atr=2.0,
        mid=1915.0,
        entry_ts_utc=ENTRY_TS,
        exit_ts_utc=EXIT_TS,
    )

    assert set(state) == {
        "symbol",
        "current_price",
        "atr",
        "atr_pct_of_price",
        "minutes_to_exit",
        "entry_time_utc",
        "exit_time_utc",
        "day_of_week",
        "net_change",
        "range_high",
        "range_low",
        "range_position",
        "ret_1h",
        "ret_4h",
        "recent_bars",
    }
    assert state["recent_bars"] == []
    for key in ("net_change", "range_high", "range_low", "range_position", "ret_1h", "ret_4h"):
        assert state[key] is None
    assert state["minutes_to_exit"] == 45
