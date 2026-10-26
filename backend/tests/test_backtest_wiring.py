"""Backtest wiring regression tests (review MUST-FIX findings).

Strategy-level tests drive :class:`GoldStrategy` through Cerebro with a
stubbed detector (a setup on every bar) so price paths fully control opens
and closes; the runner-level tests prove the contract path end to end.
Covers: Kelly sizing from simulated closes, gates 1-4 threading, timeframe
validation, session windows, trailed-stop exit booking, and the single
breakeven basis shared by trade labels and stats.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import backtrader as bt
import pytest

from app.backtest.adapter import make_feed
from app.backtest.bt_strategy import DecisionRecord, GoldStrategy
from app.backtest.costs import CostConfig, exit_fill_price, round_trip_usd_cost
from app.backtest.runner import (
    BacktestParams,
    BacktestRunner,
    BacktestValidationError,
    _simulate,
)
from app.backtest.stats import classify_trade, compute_stats
from app.broker.base import Bar, SymbolSpec
from app.db.client import MongoDatabase
from app.db.repositories import OhlcRepository
from app.risk.kelly import kelly_risk_pct
from app.strategy.detector import DetectorResult, Setup
from app.strategy.params import StrategyParams

EQUITY = 100_000.0
MON_12H = int(datetime(2026, 9, 14, 12, 0, tzinfo=UTC).timestamp())
WED_12H = int(datetime(2026, 9, 16, 12, 0, tzinfo=UTC).timestamp())


def _bar(t: int, o: float, h: float, lo: float, c: float) -> Bar:
    return Bar(time=t, open=o, high=h, low=lo, close=c, volume=1)


def _spec() -> SymbolSpec:
    return SymbolSpec(
        symbol="XAUUSD-VIP",
        digits=2,
        point=0.01,
        contract_size=100.0,
        tick_value=1.0,
        volume_min=0.01,
        volume_step=0.01,
        visible=True,
    )


def _cfg(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "riskPerTradePct": 1.0,
        "dailyLossCapPct": 4.0,
        "drawdownGatePct": 5.0,
        "openRiskCapPct": 100.0,
        "maxPositionPct": 100000.0,
        "kellyFraction": 0.25,
        "atrPeriod": 14,
        "coolingOffHours": 24,
        "atrSlMultiplier": 1.5,
        "riskReward": 2.0,
        "trailingStopEnabled": False,
        "atrTrailMultiplier": 2.0,
        "breakEvenBufferPoints": 10.0,
    }
    base.update(overrides)
    return base


def _stub_always_long(monkeypatch: pytest.MonkeyPatch, atr: float = 2.0) -> None:
    """Every bar evaluates to a long setup at its close with fixed ATR."""

    def _fake(
        h4: Any, h1: Any, m15: Any, sparams: Any = None, *, event_windows: Any = ()
    ) -> DetectorResult:
        price = float(m15[-1].close)
        setup = Setup(
            direction="long",
            bias="long",
            trigger_price=price,
            atr_at_trigger=atr,
            reasons=("setup-ok",),
            touched_level=None,
        )
        return DetectorResult(bias="long", setup=setup, reasons=("setup-ok",), atr=atr)

    monkeypatch.setattr("app.backtest.bt_strategy.detector.evaluate", _fake)


def _run_strategy(
    m15: list[Bar],
    cfg: dict[str, Any],
    *,
    equity: float = EQUITY,
    trailing: bool = False,
) -> list[DecisionRecord]:
    """Run the strategy record-only over ``m15`` and return its decisions."""
    spec = _spec()
    stub = _bar(m15[0].time - 3600, 2000.0, 2000.5, 1999.5, 2000.0)
    cerebro = bt.Cerebro()
    cerebro.adddata(make_feed(m15), name="M15")
    cerebro.adddata(make_feed([stub]), name="H1")
    cerebro.adddata(make_feed([stub]), name="H4")
    cerebro.addstrategy(
        GoldStrategy,
        m15_bars=m15,
        h1_bars=[stub],
        h4_bars=[stub],
        strategy_params=StrategyParams(),
        risk_config=dict(cfg),
        spec=spec,
        equity=equity,
        blocked_windows=(),
        flat_time="21:45",
        trailing_enabled=trailing,
        trade_enabled=False,
    )
    (strat,) = cerebro.run()
    return list(strat.decisions)


def _weekday_noons(start_s: int, n: int) -> list[int]:
    """``n`` weekday 12:00-UTC-spaced timestamps starting at ``start_s``."""
    out: list[int] = []
    day = start_s
    while len(out) < n:
        if datetime.fromtimestamp(day, tz=UTC).weekday() < 5:
            out.append(day)
        day += 86_400
    return out


# ---------------------------------------------------------------------------
# 1. Kelly is applied from simulated closed trades
# ---------------------------------------------------------------------------


def test_kelly_shrinks_sizing_after_mixed_history(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_always_long(monkeypatch, atr=2.0)
    # riskReward 1.0 with alternating TP/SL gives payoff < 1 at win-rate 0.5,
    # so full Kelly is negative -> kelly 0 once the 20-trade minimum fills.
    cfg = _cfg(riskReward=1.0)
    stamps = _weekday_noons(MON_12H, 44)
    m15: list[Bar] = []
    for i, stamp in enumerate(stamps):
        if i % 2 == 0:
            m15.append(_bar(stamp, 2000.0, 2000.5, 1999.5, 2000.0))  # open bar
        elif (i // 2) % 2 == 0:
            m15.append(_bar(stamp, 2000.0, 2003.5, 1999.5, 2002.0))  # TP +3
        else:
            m15.append(_bar(stamp, 2000.0, 2000.5, 1996.5, 1998.0))  # SL -3
    decisions = _run_strategy(m15, cfg)
    opened = [d for d in decisions if d.sim_event == "opened"]
    assert len(opened) == 22
    # Fixed-cap path for the first 20 trades: 1000 USD / (3.0 * 100) = 3.33.
    assert opened[0].lots == pytest.approx(3.33)
    assert all(o.lots > 1.0 for o in opened[:20])
    assert opened[0].kelly_pct == pytest.approx(1.0)  # cap below the minimum
    # After 20 mixed closes Kelly collapses to 0 -> broker minimum size.
    assert opened[20].lots == pytest.approx(0.01)
    assert opened[20].kelly_pct == pytest.approx(0.0)
    assert opened[21].lots == pytest.approx(0.01)


def test_kelly_pct_matches_rolling_window_math(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_always_long(monkeypatch, atr=2.0)
    cfg = _cfg(riskReward=1.0)
    stamps = _weekday_noons(MON_12H, 12)
    # Alternate open/TP-close like the shrink test but only 6 trades.
    path: list[Bar] = []
    for i, stamp in enumerate(stamps):
        if i % 2 == 0:
            path.append(_bar(stamp, 2000.0, 2000.5, 1999.5, 2000.0))
        elif (i // 2) % 2 == 0:
            path.append(_bar(stamp, 2000.0, 2003.5, 1999.5, 2002.0))
        else:
            path.append(_bar(stamp, 2000.0, 2000.5, 1996.5, 1998.0))
    decisions = _run_strategy(path, cfg)
    # Fewer than 20 closes -> Kelly returns the fixed cap verbatim.
    for decision in decisions:
        assert decision.kelly_pct == pytest.approx(
            kelly_risk_pct([], kelly_fraction=0.25, risk_cap_pct=1.0)
        )


# ---------------------------------------------------------------------------
# 2. Gates 1-4 are threaded (daily loss halts, drawdown cools down)
# ---------------------------------------------------------------------------


def test_daily_loss_gate_halts_entries_same_day(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_always_long(monkeypatch, atr=2.0)
    cfg = _cfg(riskPerTradePct=5.0)  # ~5.9% loss on the stop-out
    monday = MON_12H
    m15 = [
        _bar(monday, 2000.0, 2000.5, 1999.5, 2000.0),  # open, 16.66 lots
        _bar(monday + 3600, 2000.0, 2000.5, 1990.0, 1990.0),  # gap SL exit
        _bar(monday + 7200, 1990.0, 1990.5, 1989.5, 1990.0),  # setup, same day
    ]
    decisions = _run_strategy(m15, cfg)
    assert decisions[0].sim_event == "opened"
    assert decisions[0].lots == pytest.approx(16.66)
    assert decisions[1].sim_event == "sl"
    halted = decisions[2]
    assert halted.sim_event is None
    assert halted.veto_gate == "daily_loss"


def test_drawdown_gate_trips_and_cools_down(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_always_long(monkeypatch, atr=2.0)
    cfg = _cfg(riskPerTradePct=3.0)  # ~3.55% per stop-out: daily holds, peak breaks
    mon, tue, wed, thu = _weekday_noons(MON_12H, 4)
    m15 = [
        _bar(mon, 2000.0, 2000.5, 1999.5, 2000.0),  # open, 10 lots
        _bar(mon + 3600, 2000.0, 2000.5, 1990.0, 1990.0),  # SL: -3.55%
        _bar(tue, 1990.0, 1990.5, 1989.5, 1990.0),  # open again (daily holds)
        _bar(tue + 3600, 1990.0, 1990.5, 1980.0, 1980.0),  # SL: peak-to-trough >5%
        _bar(wed, 1980.0, 1980.5, 1979.5, 1980.0),  # fresh drawdown trip → veto + arm
        _bar(thu, 1980.0, 1980.5, 1979.5, 1980.0),  # cooldown expired (wed+24h): resume
    ]
    decisions = _run_strategy(m15, cfg)
    assert decisions[0].sim_event == "opened"
    assert decisions[2].sim_event == "opened"
    assert decisions[4].veto_gate == "drawdown"
    assert decisions[4].sim_event is None
    # Cooldown armed on the fresh trip expires at thu noon; the baseline is reset
    # to the current equity, so the next setup is NOT vetoed (trading resumes).
    assert decisions[5].veto_gate is None
    assert decisions[5].sim_event == "opened"


def test_open_risk_gate_vetoes_second_setup_on_backtest_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_always_long(monkeypatch, atr=2.0)
    # SL 3.0 -> ~999 USD risk per setup (~1% of 100k). Cap 1.5% lets the
    # first open through but vetoes the next setup while it is still open
    # (aggregate ~2% > 1.5%). Veto can only arise from the wired
    # positions+specs threading in GoldStrategy._on_bar.
    cfg = _cfg(openRiskCapPct=1.5)
    monday = MON_12H
    m15 = [
        _bar(monday, 2000.0, 2000.5, 1999.5, 2000.0),  # open @2000, SL 1997
        _bar(monday + 900, 2000.0, 2000.5, 1999.5, 2000.0),  # setup while open
    ]
    decisions = _run_strategy(m15, cfg)
    assert decisions[0].sim_event == "opened"
    assert decisions[0].veto_gate is None
    halted = decisions[1]
    assert halted.sim_event is None
    assert halted.veto_gate == "open_risk"
    assert halted.sim_open is True
    assert [d for d in decisions if d.sim_event == "opened"] == [decisions[0]]


def test_max_notional_gate_vetoes_on_backtest_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_always_long(monkeypatch, atr=2.0)
    # Even the floored minimum (0.01 lots @2000 x 100 = 2% of 100k) breaches
    # a 1% cap, so the very first setup vetoes via gate 6 on the wired path.
    cfg = _cfg(maxPositionPct=1.0)
    m15 = [_bar(MON_12H, 2000.0, 2000.5, 1999.5, 2000.0)]
    decisions = _run_strategy(m15, cfg)
    assert decisions[0].sim_event is None
    assert decisions[0].veto_gate == "max_notional"
    assert decisions[0].sim_open is False


# ---------------------------------------------------------------------------
# 3. Session windows gate entries; timeframes validate loudly
# ---------------------------------------------------------------------------


def test_session_allowlist_vetoes_off_session_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_always_long(monkeypatch, atr=2.0)
    wed_02h = int(datetime(2026, 9, 16, 2, 0, tzinfo=UTC).timestamp())
    m15 = [_bar(wed_02h + i * 900, 2000.0, 2000.5, 1999.5, 2000.0) for i in range(4)]
    blocked = _run_strategy(m15, _cfg(sessionWindows=["london"]))
    assert all(d.veto_gate == "session" for d in blocked)
    assert all(d.sim_event is None for d in blocked)
    allowed = _run_strategy(m15, _cfg(sessionWindows=["asian"]))
    assert allowed[0].sim_event == "opened"


def _run_strategy_sparams(
    m15: list[Bar],
    cfg: dict[str, Any],
    sparams: StrategyParams,
) -> list[DecisionRecord]:
    """Run the strategy record-only with an explicit ``StrategyParams``."""
    stub = _bar(m15[0].time - 3600, 2000.0, 2000.5, 1999.5, 2000.0)
    cerebro = bt.Cerebro()
    cerebro.adddata(make_feed(m15), name="M15")
    cerebro.adddata(make_feed([stub]), name="H1")
    cerebro.adddata(make_feed([stub]), name="H4")
    cerebro.addstrategy(
        GoldStrategy,
        m15_bars=m15,
        h1_bars=[stub],
        h4_bars=[stub],
        strategy_params=sparams,
        risk_config=dict(cfg),
        spec=_spec(),
        equity=EQUITY,
        blocked_windows=(),
        flat_time="21:45",
        trailing_enabled=False,
        trade_enabled=False,
    )
    (strat,) = cerebro.run()
    return list(strat.decisions)


def test_blocked_hours_utc_vetoes_entries_in_blocked_hours(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An hour-blocked bar vetoes with ``hour``; an allowed hour opens."""
    _stub_always_long(monkeypatch, atr=2.0)
    wed_02h = int(datetime(2026, 9, 16, 2, 0, tzinfo=UTC).timestamp())
    # 02:00–05:00 are hour-blocked; 12:00 is allowed. All are inside the session
    # allowlist, so the hour gate is the only difference between the two.
    m15 = [
        _bar(wed_02h, 2000.0, 2000.5, 1999.5, 2000.0),  # 02:00 blocked
        _bar(wed_02h + 3600, 2000.0, 2000.5, 1999.5, 2000.0),  # 03:00 blocked
        _bar(wed_02h + 7200, 2000.0, 2000.5, 1999.5, 2000.0),  # 04:00 blocked
        _bar(wed_02h + 36000, 2000.0, 2000.5, 1999.5, 2000.0),  # 12:00 allowed
    ]
    cfg = _cfg(sessionWindows=["asian", "london", "newyork"])
    sparams = StrategyParams(blocked_hours_utc=(2, 3, 4))
    decisions = _run_strategy_sparams(m15, cfg, sparams)
    blocked = decisions[:3]
    assert all(d.veto_gate == "hour" for d in blocked)
    assert all(d.sim_event is None for d in blocked)
    assert decisions[3].veto_gate is None
    assert decisions[3].sim_event == "opened"


def test_blocked_hours_default_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default ``()`` hour block changes nothing (parity invariant)."""
    _stub_always_long(monkeypatch, atr=2.0)
    wed_02h = int(datetime(2026, 9, 16, 2, 0, tzinfo=UTC).timestamp())
    m15 = [_bar(wed_02h + i * 900, 2000.0, 2000.5, 1999.5, 2000.0) for i in range(4)]
    default = _run_strategy_sparams(m15, _cfg(sessionWindows=["asian"]), StrategyParams())
    explicit = _run_strategy_sparams(
        m15, _cfg(sessionWindows=["asian"]), StrategyParams(blocked_hours_utc=())
    )
    assert default == explicit
    assert default[0].sim_event == "opened"


async def test_runner_rejects_unsupported_timeframes(test_db: MongoDatabase) -> None:
    runner = BacktestRunner(test_db)
    with pytest.raises(BacktestValidationError):
        await runner.start(
            BacktestParams(
                riskPct=1.0,
                kellyFraction=0.25,
                sessionWindows=["london"],
                biasTimeframe="H1",
                entryTimeframe="M15",
                trailingStop=False,
                dateFrom="2026-09-01",
                dateTo="2026-09-17",
                atrPeriod=14,
            )
        )
    with pytest.raises(BacktestValidationError):
        await runner.start(
            BacktestParams(
                riskPct=1.0,
                kellyFraction=0.25,
                sessionWindows=["london"],
                biasTimeframe="H4",
                entryTimeframe="H1",
                trailingStop=False,
                dateFrom="2026-09-01",
                dateTo="2026-09-17",
                atrPeriod=14,
            )
        )


async def test_runner_session_subset_blocks_off_session_trades(
    test_db: MongoDatabase,
) -> None:
    """End to end: an asian-only allowlist on london-hour bars yields no trades."""
    repo = OhlcRepository(test_db)
    h1 = [_bar(WED_12H - (64 - i) * 3600, 1995.0, 2006.0, 1994.0, 2000.0) for i in range(65)]
    h4 = [
        _bar(WED_12H - (59 - i) * 14400, 2000.0 + i, 2002.0 + i, 1998.0 + i, 2001.0 + i)
        for i in range(60)
    ]
    m15 = [_bar(WED_12H + i * 900, 2000.0, 2001.0, 1999.0, 2000.0) for i in range(33)]
    await repo.upsert_bars("XAUUSD-VIP", "M15", m15)
    await repo.upsert_bars("XAUUSD-VIP", "H1", h1)
    await repo.upsert_bars("XAUUSD-VIP", "H4", h4)

    def _params(sessions: list[str]) -> BacktestParams:
        return BacktestParams(
            riskPct=1.0,
            kellyFraction=0.25,
            sessionWindows=sessions,  # type: ignore[arg-type]
            biasTimeframe="H4",
            entryTimeframe="M15",
            trailingStop=False,
            dateFrom="2026-09-01",
            dateTo="2026-09-17",
            atrPeriod=14,
        )

    runner = BacktestRunner(test_db)
    asian_only = await runner.start(
        _params(["asian"]), risk_overrides={"maxPositionPct": 1000.0}
    )
    run = await runner.wait_for(asian_only, timeout_s=120.0)
    assert run["status"] == "complete"
    assert run["stats"]["totalTrades"] == 0
    # The detector switches exposed in Settings are persisted in the run
    # sidecar so a live config stays reproducible from the recorded run.
    assert run["strategyParams"]["allowLongs"] is True
    assert run["strategyParams"]["counterTrendEnabled"] is False


# ---------------------------------------------------------------------------
# 4. Trailed-stop exits book at the trailed stop
# ---------------------------------------------------------------------------


def test_trailed_stop_exit_differs_from_original_sl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_always_long(monkeypatch, atr=2.0)
    cfg = _cfg()
    t0 = WED_12H
    # 15-minute lead-in inside london hours (hourly spacing would cross the
    # 21:00-22:00 rollover block and veto entries there — correctly).
    m15 = [
        _bar(t0 - 900 * i, 2000.0, 2000.5, 1999.5, 2000.0) for i in range(14, 0, -1)
    ]
    m15 += [
        _bar(t0, 2000.0, 2000.5, 1999.5, 2000.0),  # open @2000, SL 1997, TP 2006
        _bar(t0 + 900, 2000.0, 2005.0, 2001.5, 2004.0),  # rally: trail -> 2001
        _bar(t0 + 1800, 2004.0, 2004.5, 2000.5, 2001.0),  # reversal takes the trail
    ]
    decisions = _run_strategy(m15, cfg, trailing=True)
    # The stub opens on the first lead-in bar; the flat lead-in never touches
    # SL/TP, so the rally bar ratchets the trail and the reversal takes it.
    assert decisions[0].sim_event == "opened"
    assert decisions[15].trailing_sl == pytest.approx(2001.0)
    closed = decisions[16]
    assert closed.sim_event == "sl"
    assert closed.exit_mid == pytest.approx(2001.0)
    assert closed.exit_mid != pytest.approx(1997.0)  # the original SL is stale

    trades, _ = _simulate(
        decisions,
        m15,
        StrategyParams(),
        cfg,
        CostConfig(),
        EQUITY,
        _spec(),
    )
    assert len(trades) == 1
    assert trades[0]["exit"] == pytest.approx(exit_fill_price(2001.0, "long", CostConfig()))
    assert trades[0]["exit"] != pytest.approx(exit_fill_price(1997.0, "long", CostConfig()))


# ---------------------------------------------------------------------------
# 5. One breakeven basis for trade labels and stats
# ---------------------------------------------------------------------------


def test_small_trade_label_matches_its_stats_bucket() -> None:
    costs = CostConfig()
    small_thr = round_trip_usd_cost(0.01, costs)
    big_thr = round_trip_usd_cost(2.0, costs)
    pnls = [3.0, 1000.0]
    # The old median-lots basis (55 USD) mislabels the dust win as breakeven.
    legacy = compute_stats([100000.0, 100003.0, 101003.0], pnls, big_thr / 2)
    assert legacy.win_rate == pytest.approx(0.5)
    assert classify_trade(3.0, small_thr) == "win"
    # The per-trade basis agrees with each trade's own outcome label.
    fixed = compute_stats(
        [100000.0, 100003.0, 101003.0],
        pnls,
        big_thr / 2,
        breakeven_thresholds=[small_thr, big_thr],
    )
    assert fixed.win_rate == pytest.approx(1.0)
    assert fixed.total_trades == 2
    assert fixed.net_pnl == pytest.approx(1003.0)


def test_compute_stats_rejects_ragged_thresholds() -> None:
    with pytest.raises(ValueError):
        compute_stats([1.0, 2.0], [5.0], 1.0, breakeven_thresholds=[1.0, 2.0])
    with pytest.raises(ValueError):
        compute_stats([1.0, 2.0], [5.0], 1.0, breakeven_thresholds=[-1.0])
