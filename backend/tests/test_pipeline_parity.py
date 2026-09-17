"""Pipeline ↔ backtest trigger parity (plan §12 parity row).

The detector output is the one trigger both consumers share: the setup the
pipeline runner fires on must be identical (direction, trigger price,
trigger bar) to the setup the Backtrader strategy acted on over the same
scripted bars. Fixtures are local so this test pins behaviour independently
of the backtest-parity suite. No network, no weights, no MT5: the runner
uses ``FakeLLM`` + injected inputs.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import backtrader as bt
from test_agents_nodes import (
    make_calendar,
    make_forecast_ok,
    make_news,
    make_risk_inputs,
    make_spec,
)

from app.agents.state import BarBundle, SetupBundle
from app.agents.trader import TraderConfig, expected_sl_tp
from app.api.routes_agents import _resolve_setup
from app.backtest.adapter import apply_costs, make_feed
from app.backtest.bt_strategy import DecisionRecord, GoldStrategy
from app.backtest.costs import CostConfig
from app.broker.base import Bar
from app.llm.fake import FakeLLM
from app.services.pipeline import run_pipeline_for_setup
from app.strategy.detector import evaluate as evaluate_detector
from app.strategy.params import StrategyParams
from app.timeframes import Timeframe

GOLD = "XAUUSD-VIP"
WED_START = int(datetime(2026, 9, 16, 12, 0, tzinfo=UTC).timestamp())
EQUITY = 100_000.0


def _bar(t: int, o: float, h: float, lo: float, c: float) -> Bar:
    return Bar(time=t, open=o, high=h, low=lo, close=c, volume=1)


def _h4_long(end: int) -> list[Bar]:
    bars: list[Bar] = []
    prev = 1998.0
    for i in range(60):
        c = 2000.0 + i * 2.0
        bars.append(_bar(end - (59 - i) * 14400, prev, max(prev, c) + 1.5, min(prev, c) - 1.5, c))
        prev = c
    return bars


def _h1_span(end: int) -> list[Bar]:
    bars: list[Bar] = []
    prev = 1995.0
    for i in range(65):
        frac = abs(((i % 20) - 10) / 10)
        c = 1995.0 + 10.0 * frac
        bars.append(_bar(end - (64 - i) * 3600, prev, max(prev, c) + 1.0, min(prev, c) - 1.0, c))
        prev = c
    return bars


def _wed_m15() -> list[Bar]:
    bars: list[Bar] = []
    prev = 2000.0
    for i in range(16):
        c = prev + (1.0 if i % 2 == 0 else -1.0)
        bars.append(_bar(WED_START + i * 900, prev, max(prev, c) + 1.0, min(prev, c) - 1.0, c))
        prev = c
    bars.append(_bar(WED_START + 16 * 900, prev - 0.2, prev + 1.0, prev - 2.0, prev + 0.2))
    return bars


class MemoryOhlc:
    """Oldest-first ``get_latest`` over scripted series (no Mongo)."""

    def __init__(self, h4: list[Bar], h1: list[Bar], m15: list[Bar]) -> None:
        self._series = {"H4": h4, "H1": h1, "M15": m15}

    async def get_latest(self, symbol: str, timeframe: Timeframe, count: int) -> list[Bar]:
        assert symbol == GOLD
        return list(self._series[timeframe][-count:])


def _bt_trigger(h4: list[Bar], h1: list[Bar], m15: list[Bar]) -> DecisionRecord:
    cerebro = bt.Cerebro()
    cerebro.adddata(make_feed(m15), name="M15")
    cerebro.adddata(make_feed(h1), name="H1")
    cerebro.adddata(make_feed(h4), name="H4")
    apply_costs(cerebro, CostConfig())
    cerebro.addstrategy(
        GoldStrategy,
        m15_bars=m15,
        h1_bars=h1,
        h4_bars=h4,
        strategy_params=StrategyParams(),
        risk_config={
            "riskPerTradePct": 1.0,
            "dailyLossCapPct": 4.0,
            "drawdownGatePct": 5.0,
            "openRiskCapPct": 3.0,
            "maxPositionPct": 1000.0,
            "kellyFraction": 0.25,
            "atrPeriod": 14,
            "coolingOffHours": 24,
            "trailingStopEnabled": False,
        },
        spec=make_spec(),
        equity=EQUITY,
        blocked_windows=(),
        flat_time="21:45",
        trade_enabled=False,
    )
    (strat,) = cerebro.run()
    decisions = list(strat.decisions)
    assert len(decisions) == len(m15)
    triggered = [record for record in decisions if record.setup_direction is not None]
    assert len(triggered) == 1
    return triggered[0]


async def test_pipeline_trigger_matches_backtest_decision() -> None:
    h4, h1, m15 = _h4_long(WED_START), _h1_span(WED_START), _wed_m15()

    direct = evaluate_detector(h4, h1, m15)
    assert direct.setup is not None and direct.setup.direction == "long"

    resolved = await _resolve_setup(MemoryOhlc(h4, h1, m15), GOLD)  # type: ignore[arg-type]
    assert resolved is not None
    setup, bars = resolved
    assert isinstance(setup, SetupBundle) and isinstance(bars, BarBundle)

    bt_hit = _bt_trigger(h4, h1, m15)
    assert bt_hit.setup_direction == setup.direction == "long"
    assert setup.trigger_time_ms == bt_hit.bar_time * 1000 == m15[-1].time * 1000
    assert setup.trigger_price == m15[-1].close
    assert setup.reason_codes == ("setup-ok",)

    # I2: the trader cross-checks SL/TP against setup ATR — script levels
    # consistent with the resolved setup so the scripted trader passes it.
    llm = FakeLLM()
    sl, tp = expected_sl_tp("long", setup.trigger_price, setup.atr, TraderConfig())
    llm.script(
        "trader",
        json.dumps(
            {
                "decision": "trade",
                "direction": "long",
                "entry": setup.trigger_price,
                "sl": sl,
                "tp": tp,
                "confidence": 0.7,
                "rationale": "Parity scripted; ATR-consistent levels.",
            }
        ),
    )
    summary = await run_pipeline_for_setup(
        setup,
        bars,
        reason="parity",
        llm=llm,
        forecast=make_forecast_ok(),
        calendar_snapshot=make_calendar(),
        news=make_news(),
        risk_inputs=make_risk_inputs(),
    )
    assert summary.outcome == "trade"
    assert summary.proposal is not None
    assert summary.proposal["direction"] == setup.direction == "long"
