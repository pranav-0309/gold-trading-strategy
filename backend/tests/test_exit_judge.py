"""Jev exit judge: HTTP parsing, hard bounds, and lifecycle integration."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.broker.base import Bar, PositionData
from app.broker.fake import FakeBroker
from app.live.exit_judge import (
    DEFAULT_MODEL,
    ExitBounds,
    ExitDecision,
    JevExitJudge,
    apply_decision,
    build_exit_judge,
    build_state,
    deterministic_action,
)
from app.live.lifecycle import InMemoryTradeStore, LifecycleConfig, LifecycleManager

GOLD = "XAUUSD-VIP"
ENTRY = 2000.0
SL = 1997.0
TP = 2006.0
NOW_MS = int(datetime(2026, 9, 16, 12, 0, tzinfo=UTC).timestamp() * 1000)
M15_MS = 900_000


def _decision(**overrides: Any) -> ExitDecision:
    base = ExitDecision(
        action="hold_to_tp",
        confidence=0.7,
        hold_probability=0.7,
        close_probability=0.1,
        extend_probability=0.2,
        model=DEFAULT_MODEL,
        latency_ms=100.0,
        cost_usd=0.00002,
    )
    return replace(base, **overrides)


def test_apply_decision_early_close_is_bounded_by_min_bars_and_thresholds() -> None:
    close = _decision(
        action="close_now", confidence=0.7, hold_probability=0.2, close_probability=0.7
    )
    bounds = ExitBounds()
    assert apply_decision(close, bars_held=1, r_now=0.1, bounds=bounds) == "hold"
    assert apply_decision(close, bars_held=2, r_now=0.1, bounds=bounds) == "close"
    assert (
        apply_decision(replace(close, close_probability=0.6), bars_held=2, r_now=0.1, bounds=bounds)
        == "fallback"
    )
    assert (
        apply_decision(replace(close, confidence=0.6), bars_held=2, r_now=0.1, bounds=bounds)
        == "fallback"
    )


def test_apply_decision_profit_hold_loss_floor_and_caps() -> None:
    hold = _decision()
    bounds = ExitBounds()
    assert apply_decision(hold, bars_held=17, r_now=0.6, bounds=bounds) == "hold"
    assert apply_decision(hold, bars_held=17, r_now=-0.6, bounds=bounds) == "close"
    assert apply_decision(hold, bars_held=24, r_now=-0.3, bounds=bounds) == "close"
    assert apply_decision(hold, bars_held=25, r_now=0.3, bounds=bounds) == "hold"
    assert apply_decision(hold, bars_held=32, r_now=0.3, bounds=bounds) == "close"
    assert (
        apply_decision(replace(hold, hold_probability=0.6), bars_held=17, r_now=0.6, bounds=bounds)
        == "fallback"
    )


def test_apply_decision_loss_floor_is_model_independent() -> None:
    bounds = ExitBounds()
    assert apply_decision(None, bars_held=1, r_now=-0.6, bounds=bounds) == "close"
    assert apply_decision(None, bars_held=1, r_now=0.1, bounds=bounds) == "fallback"


def test_deterministic_action_extends_only_a_profitable_trade() -> None:
    assert deterministic_action(
        bars_held=15,
        r_now=0.6,
        base_bars=16,
        extended_bars=32,
        hold_min_r=0.5,
        already_extended=False,
    ) == ("hold", False)
    assert deterministic_action(
        bars_held=16,
        r_now=0.6,
        base_bars=16,
        extended_bars=32,
        hold_min_r=0.5,
        already_extended=False,
    ) == ("hold", True)
    assert deterministic_action(
        bars_held=16,
        r_now=0.4,
        base_bars=16,
        extended_bars=32,
        hold_min_r=0.5,
        already_extended=False,
    ) == ("close", False)
    assert deterministic_action(
        bars_held=31,
        r_now=0.2,
        base_bars=16,
        extended_bars=32,
        hold_min_r=0.5,
        already_extended=True,
    ) == ("hold", True)
    assert deterministic_action(
        bars_held=32,
        r_now=0.2,
        base_bars=16,
        extended_bars=32,
        hold_min_r=0.5,
        already_extended=True,
    ) == ("close", True)


async def test_jev_client_parses_noul_and_choice() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/v1/systemone")
        return httpx.Response(
            200,
            json={
                "model": DEFAULT_MODEL,
                "answers": {
                    "hold": {"type": "noul", "noul": 0.46},
                    "action": {
                        "type": "choice",
                        "choice": "hold_to_tp",
                        "confidence": 0.64,
                        "probabilities": {"close_now": 0.28, "hold_to_tp": 0.64, "extend": 0.08},
                    },
                },
                "usage": {"input_tokens": 500, "output_tokens": 20},
            },
        )

    judge = JevExitJudge(api_key="test-key", transport=httpx.MockTransport(handler), timeout_s=0.5)
    decision = await judge.decide({"symbol": GOLD})

    assert decision is not None
    assert decision.action == "hold_to_tp"
    assert decision.hold_probability == pytest.approx(0.46)
    assert decision.confidence == pytest.approx(0.64)
    assert decision.close_probability == pytest.approx(0.28)
    assert decision.cost_usd == pytest.approx(500 * 0.042 / 1_000_000)


async def test_jev_client_failures_return_none() -> None:
    assert await JevExitJudge(api_key=None).decide({}) is None
    assert (
        await JevExitJudge(
            api_key="k",
            transport=httpx.MockTransport(lambda request: httpx.Response(500)),
        ).decide({})
        is None
    )
    assert (
        await JevExitJudge(
            api_key="k",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"answers": {"action": {}}})
            ),
        ).decide({})
        is None
    )


def test_build_exit_judge_requires_the_existing_gateway_key() -> None:
    no_key = SimpleNamespace(
        ai_gateway_api_key=None,
        openrouter_api_key=None,
        exit_judge_model=DEFAULT_MODEL,
        exit_judge_base_url="https://ai-gateway.vercel.sh/typesafe",
        exit_judge_timeout_s=2.0,
    )
    assert build_exit_judge(no_key) is None
    with_key = SimpleNamespace(**{**vars(no_key), "ai_gateway_api_key": "key"})
    assert build_exit_judge(with_key) is not None


def test_build_state_contains_price_r_and_indicators() -> None:
    bars = [
        Bar(
            time=(NOW_MS - (16 - index) * M15_MS) // 1000,
            open=ENTRY,
            high=ENTRY + 1.5,
            low=ENTRY - 1.0,
            close=ENTRY + 0.2,
            volume=1,
        )
        for index in range(16)
    ]
    leg = {
        "symbol": GOLD,
        "direction": "long",
        "entry": ENTRY,
        "initialSl": SL,
        "tp": TP,
        "excursion": ENTRY + 2.0,
        "riskInputs": {"atr": 2.0},
    }
    state = build_state(
        leg=leg,
        current_price=ENTRY + 1.8,
        bars=bars,
        bars_held=16,
        time_stop_bars=16,
        now_ms=NOW_MS,
        spread=0.2,
    )
    assert state["r_now"] == pytest.approx(0.6)
    assert state["mfe_r"] == pytest.approx(2.0 / 3.0)
    assert state["mae_r"] == pytest.approx(1.0 / 3.0)
    assert state["tp_r"] == pytest.approx(2.0)
    assert state["sl_r"] == -1.0
    assert state["bars_held"] == 16
    assert state["session"] == "london"
    assert len(state["recent_bars"]) == 4
    assert state["atr"] is not None
    assert state["rsi14"] is not None


class FakeJudge:
    """ExitJudge double returning a scripted decision and recording states."""

    def __init__(self, decision: ExitDecision | None) -> None:
        self.decision = decision
        self.states: list[dict[str, Any]] = []

    async def decide(self, state: Any) -> ExitDecision | None:
        self.states.append(dict(state))
        return self.decision


def _settings(mode: str) -> SimpleNamespace:
    return SimpleNamespace(
        exitJudgeMode=mode,
        exitJudgeMinBars=2,
        exitJudgeMaxBars=32,
        exitJudgeLossGraceBars=8,
        exitJudgeProfitFloorR=0.25,
        exitJudgeLossFloorR=-0.5,
        exitJudgeHoldThreshold=0.65,
        exitJudgeCloseThreshold=0.65,
    )


def _bars(count: int) -> list[Bar]:
    return [
        Bar(
            time=(NOW_MS - count * M15_MS + index * M15_MS) // 1000,
            open=ENTRY,
            high=ENTRY + 1.5,
            low=ENTRY - 1.0,
            close=ENTRY + 0.2,
            volume=1,
        )
        for index in range(count)
    ]


async def _manager(
    *,
    bars: list[Bar],
    judge: FakeJudge | None,
    mode: str,
    opened_bars: int,
) -> tuple[LifecycleManager, InMemoryTradeStore, FakeBroker]:
    store, broker = InMemoryTradeStore(), FakeBroker()
    opened = NOW_MS - opened_bars * M15_MS
    await store.record_open(
        "101",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=SL,
        tp=TP,
        opened_at_ms=opened,
        session="london",
        setup_id="setup-1",
        risk_inputs={"entryAtr": 2.0},
    )
    broker.open_positions = [
        PositionData(
            ticket=101,
            symbol=GOLD,
            side="long",
            volume=1.0,
            price_open=ENTRY,
            sl=SL,
            tp=TP,
            time_ms=opened,
            profit=0.0,
            swap=0.0,
        )
    ]

    async def bars_fn(symbol: str, from_ms: int, to_ms: int) -> list[Bar]:
        return bars

    manager = LifecycleManager(
        store,
        broker,
        config=LifecycleConfig(
            trailing_enabled=False,
            time_stop_bars=16,
            time_stop_hold_min_r=0.5,
            time_stop_extended_bars=32,
        ),
        bars_fn=bars_fn,
        contract_size=100.0,
        exit_judge=judge,
        exit_judge_settings_fn=lambda: _settings(mode),
    )
    return manager, store, broker


async def test_live_judge_closes_early() -> None:
    close = _decision(
        action="close_now", confidence=0.7, hold_probability=0.2, close_probability=0.7
    )
    judge = FakeJudge(close)
    manager, store, _ = await _manager(bars=_bars(2), judge=judge, mode="live", opened_bars=2)
    result = await manager.run_cycle(
        prices={GOLD: (ENTRY + 0.3, ENTRY + 0.3)},
        now_ms=NOW_MS,
        now_utc=datetime(2026, 9, 16, 12, 0, tzinfo=UTC),
    )
    assert result.time_closed == ("101",)
    assert len(judge.states) == 1
    assert judge.states[0]["bars_held"] == 2
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert leg["closeReason"] == "exit-judge"


async def test_judge_off_and_shadow_do_not_change_the_exit() -> None:
    close = _decision(
        action="close_now", confidence=0.7, hold_probability=0.2, close_probability=0.7
    )
    for mode, expected_calls in (("off", 0), ("shadow", 1)):
        judge = FakeJudge(close)
        manager, _, _ = await _manager(bars=_bars(2), judge=judge, mode=mode, opened_bars=2)
        result = await manager.run_cycle(
            prices={GOLD: (ENTRY + 0.3, ENTRY + 0.3)},
            now_ms=NOW_MS,
            now_utc=datetime(2026, 9, 16, 12, 0, tzinfo=UTC),
        )
        assert result.time_closed == ()
        assert len(judge.states) == expected_calls


async def test_live_judge_hold_respects_the_loss_floor() -> None:
    hold = _decision()
    judge = FakeJudge(hold)
    manager, _, _ = await _manager(bars=_bars(2), judge=judge, mode="live", opened_bars=2)
    result = await manager.run_cycle(
        prices={GOLD: (ENTRY - 1.8, ENTRY - 1.8)},  # -0.6R
        now_ms=NOW_MS,
        now_utc=datetime(2026, 9, 16, 12, 0, tzinfo=UTC),
    )
    assert result.time_closed == ("101",)


async def test_live_judge_hold_survives_the_next_poll() -> None:
    """A Jev hold at the base bar must not be undone 5s later by the rule."""
    hold = _decision()  # hold_to_tp, hold 0.7, confidence 0.7
    judge = FakeJudge(hold)
    manager, _, _ = await _manager(bars=_bars(16), judge=judge, mode="live", opened_bars=16)
    prices = {GOLD: (ENTRY + 1.2, ENTRY + 1.2)}  # +0.4R, below the 0.5R rule
    now = datetime(2026, 9, 16, 12, 0, tzinfo=UTC)

    first = await manager.run_cycle(prices=prices, now_ms=NOW_MS, now_utc=now)
    second = await manager.run_cycle(prices=prices, now_ms=NOW_MS, now_utc=now)

    assert first.time_closed == ()
    assert second.time_closed == ()
    assert len(judge.states) == 1


async def test_live_judge_fallback_uses_the_deterministic_extension() -> None:
    judge = FakeJudge(None)
    manager, store, _ = await _manager(bars=_bars(16), judge=judge, mode="live", opened_bars=16)
    result = await manager.run_cycle(
        prices={GOLD: (ENTRY + 1.8, ENTRY + 1.8)},  # +0.6R
        now_ms=NOW_MS,
        now_utc=datetime(2026, 9, 16, 12, 0, tzinfo=UTC),
    )
    assert result.time_closed == ()
    assert len(judge.states) == 1
    leg = await store.get_by_ticket("101")
    assert leg is not None
    assert any(
        event["kind"] == "note" and "time-stop extended" in str(event["reason"])
        for event in leg["lifecycle"]
    )
