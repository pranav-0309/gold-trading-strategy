"""Exit-shape levers: break-even at R, partial TP, and R-multiple bookkeeping.

Post-mortem §4.2 / remediation P3-1: the median loser travels ~0.5R in favour
before reversing, so the exit shape (not entry timing) is the lever. These
tests pin the new ``StrategyParams`` knobs, prove the default (all-``None``)
path is the historical book, and exercise the partial + break-even paths
deterministically on scripted bars.

The strategy is driven through Cerebro with a stubbed detector (a long setup on
every bar) so the scripted price path fully controls opens and closes — the same
harness ``test_backtest_wiring.py`` uses.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import backtrader as bt
import pytest

from app.backtest.adapter import make_feed
from app.backtest.bt_strategy import (
    DecisionRecord,
    GoldStrategy,
    SimPosition,
    roll_sim_position,
    sim_close_pnl,
)
from app.backtest.costs import CostConfig, entry_fill_price, exit_fill_price
from app.backtest.runner import _simulate
from app.broker.base import Bar, SymbolSpec
from app.strategy.detector import DetectorResult, Setup
from app.strategy.params import StrategyParams

EQUITY = 100_000.0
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


def _stub_long_from(monkeypatch: pytest.MonkeyPatch, start: int, atr: float = 2.0) -> None:
    """Long setup at every bar's close once the bar time reaches ``start``."""

    def _fake(
        h4: Any, h1: Any, m15: Any, sparams: Any = None, *, event_windows: Any = ()
    ) -> DetectorResult:
        price = float(m15[-1].close)
        if m15[-1].time < start:
            return DetectorResult(bias="long", setup=None, reasons=(), atr=atr)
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


def _lead_in(action_start: int, n: int = 15) -> list[Bar]:
    """``n`` flat range-2 bars before ``action_start`` so ATR(14) is defined.

    Each bar's true range is 2.0, so the runner's recomputed ATR at entry is
    ~2.0 and ``sl_distance`` is 3.0 (``atrSlMultiplier`` 1.5) — the R basis the
    tests assert against. None of them touch the entry's SL/TP.
    """
    return [_bar(action_start - (n - i) * 900, 2000.0, 2001.0, 1999.0, 2000.0) for i in range(n)]


def _run_strategy(
    m15: list[Bar],
    cfg: dict[str, Any],
    *,
    sparams: StrategyParams | None = None,
    trailing: bool = False,
) -> list[DecisionRecord]:
    """Run the strategy record-only over ``m15`` and return its decisions."""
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
        strategy_params=sparams if sparams is not None else StrategyParams(),
        risk_config=dict(cfg),
        spec=_spec(),
        equity=EQUITY,
        blocked_windows=(),
        flat_time="21:45",
        trailing_enabled=trailing,
        trade_enabled=False,
    )
    (strat,) = cerebro.run()
    return list(strat.decisions)


# ---------------------------------------------------------------------------
# 1. Validation
# ---------------------------------------------------------------------------


def test_exit_knobs_default_to_none() -> None:
    p = StrategyParams()
    assert p.break_even_at_r is None
    assert p.partial_tp_fraction is None
    assert p.partial_tp_at_r is None


def test_break_even_at_r_must_be_positive() -> None:
    assert StrategyParams(break_even_at_r=0.5).break_even_at_r == 0.5
    for bad in (0.0, -0.5):
        with pytest.raises(ValueError, match="break_even_at_r"):
            StrategyParams(break_even_at_r=bad)


def test_partial_fraction_bounds() -> None:
    for bad in (0.0, 1.0, -0.2, 1.2):
        with pytest.raises(ValueError, match="partial_tp_fraction"):
            StrategyParams(partial_tp_fraction=bad, partial_tp_at_r=1.0)
    assert StrategyParams(partial_tp_fraction=0.5, partial_tp_at_r=1.0).partial_tp_fraction == 0.5


def test_partial_requires_both_fields() -> None:
    with pytest.raises(ValueError, match="partial_tp_at_r"):
        StrategyParams(partial_tp_at_r=1.0)
    with pytest.raises(ValueError, match="partial_tp_fraction"):
        StrategyParams(partial_tp_fraction=0.5)
    with pytest.raises(ValueError, match="partial_tp_at_r"):
        StrategyParams(partial_tp_fraction=0.5, partial_tp_at_r=0.0)


def test_time_stop_default_and_validation() -> None:
    # Option C kept the validated unconditional ts16 default; the conditional
    # knobs are opt-in only.
    defaults = StrategyParams()
    assert defaults.time_stop_bars == 16
    assert defaults.time_stop_hold_min_r is None
    assert defaults.time_stop_extended_bars is None
    assert StrategyParams(time_stop_bars=None).time_stop_bars is None
    assert StrategyParams(time_stop_bars=24).time_stop_bars == 24
    for bad in (0, -1):
        with pytest.raises(ValueError, match="time_stop_bars"):
            StrategyParams(time_stop_bars=bad)
    with pytest.raises(ValueError, match="must be set together"):
        StrategyParams(time_stop_hold_min_r=0.5)
    with pytest.raises(ValueError, match="must be set together"):
        StrategyParams(time_stop_extended_bars=32)
    with pytest.raises(ValueError, match="time_stop_hold_min_r"):
        StrategyParams(time_stop_hold_min_r=-0.1, time_stop_extended_bars=32)
    with pytest.raises(ValueError, match="must exceed"):
        StrategyParams(time_stop_hold_min_r=0.5, time_stop_extended_bars=16)


def test_time_stop_closes_at_bar_close_after_n_bars() -> None:
    """A position open for N closed bars with no SL/TP hit is closed at the close."""
    pos = SimPosition(
        direction="long",
        lots=1.0,
        entry=2000.0,
        sl=1997.0,
        tp=2006.0,
        entry_atr=2.0,
        risk_distance=3.0,
        excursion=2000.0,
    )
    bar = _bar(WED_12H + 900, 2000.0, 2002.0, 1999.0, 2001.0)
    # bars_held=0, N=1 -> this bar (the first) times out at its close.
    first = roll_sim_position(
        pos,
        bar,
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        time_stop_bars=1,
    )
    assert first.event == "time"
    assert first.position is None
    assert first.exit_mid == bar.close
    # N=3: the first two bars stay open, the third times out.
    held = replace(pos, bars_held=2)
    third = roll_sim_position(
        held,
        bar,
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        time_stop_bars=3,
    )
    assert third.event == "time"
    # No time stop -> the same bar stays open.
    off = roll_sim_position(
        pos,
        bar,
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        time_stop_bars=None,
    )
    assert off.event is None and off.position is not None


def test_conditional_time_stop_holds_a_profitable_trade() -> None:
    pos = SimPosition(
        direction="long",
        lots=1.0,
        entry=2000.0,
        sl=1997.0,
        tp=2006.0,
        entry_atr=2.0,
        risk_distance=3.0,
        excursion=2000.0,
        bars_held=15,
    )
    bar = _bar(WED_12H + 900, 2000.0, 2002.0, 1999.0, 2001.8)  # +0.6R
    roll = roll_sim_position(
        pos,
        bar,
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        time_stop_bars=16,
        time_stop_hold_min_r=0.5,
        time_stop_extended_bars=32,
    )
    assert roll.event is None
    assert roll.position is not None
    assert roll.position.bars_held == 16
    assert roll.position.time_stop_extended is True


def test_conditional_time_stop_closes_a_stalled_trade() -> None:
    pos = SimPosition(
        direction="long",
        lots=1.0,
        entry=2000.0,
        sl=1997.0,
        tp=2006.0,
        entry_atr=2.0,
        risk_distance=3.0,
        excursion=2000.0,
        bars_held=15,
    )
    bar = _bar(WED_12H + 900, 2000.0, 2001.5, 1999.5, 2001.2)  # +0.4R
    roll = roll_sim_position(
        pos,
        bar,
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        time_stop_bars=16,
        time_stop_hold_min_r=0.5,
        time_stop_extended_bars=32,
    )
    assert roll.event == "time"
    assert roll.position is None
    assert roll.exit_mid == bar.close


def test_conditional_time_stop_closes_at_the_extended_bar() -> None:
    pos = SimPosition(
        direction="long",
        lots=1.0,
        entry=2000.0,
        sl=1997.0,
        tp=2006.0,
        entry_atr=2.0,
        risk_distance=3.0,
        excursion=2000.0,
        bars_held=31,
        time_stop_extended=True,
    )
    bar = _bar(WED_12H + 32 * 900, 2000.0, 2002.0, 1999.0, 2001.8)
    roll = roll_sim_position(
        pos,
        bar,
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        time_stop_bars=16,
        time_stop_hold_min_r=0.5,
        time_stop_extended_bars=32,
    )
    assert roll.event == "time"
    assert roll.position is None


def test_conditional_time_stop_mirrors_short() -> None:
    pos = SimPosition(
        direction="short",
        lots=1.0,
        entry=2000.0,
        sl=2003.0,
        tp=1994.0,
        entry_atr=2.0,
        risk_distance=3.0,
        excursion=2000.0,
        bars_held=15,
    )
    hold = roll_sim_position(
        pos,
        _bar(WED_12H + 900, 2000.0, 2001.0, 1998.2, 1998.4),
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        time_stop_bars=16,
        time_stop_hold_min_r=0.5,
        time_stop_extended_bars=32,
    )
    assert hold.event is None
    assert hold.position is not None and hold.position.time_stop_extended is True

    close = roll_sim_position(
        pos,
        _bar(WED_12H + 900, 2000.0, 2001.0, 1998.8, 1999.2),
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        time_stop_bars=16,
        time_stop_hold_min_r=0.5,
        time_stop_extended_bars=32,
    )
    assert close.event == "time"


def test_conditional_time_stop_does_not_override_sl_or_tp() -> None:
    pos = SimPosition(
        direction="long",
        lots=1.0,
        entry=2000.0,
        sl=1997.0,
        tp=2006.0,
        entry_atr=2.0,
        risk_distance=3.0,
        excursion=2000.0,
        bars_held=15,
    )
    hit_stop = roll_sim_position(
        pos,
        _bar(WED_12H + 900, 2000.0, 2001.0, 1996.0, 1998.0),
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        time_stop_bars=16,
        time_stop_hold_min_r=0.5,
        time_stop_extended_bars=32,
    )
    assert hit_stop.event == "sl"
    hit_tp = roll_sim_position(
        pos,
        _bar(WED_12H + 900, 2000.0, 2006.5, 1999.0, 2005.0),
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        time_stop_bars=16,
        time_stop_hold_min_r=0.5,
        time_stop_extended_bars=32,
    )
    assert hit_tp.event == "tp"


def test_time_stop_does_not_override_sl_or_tp() -> None:
    """A stop or target on the timeout bar books that exit, not the time exit."""
    pos = SimPosition(
        direction="long",
        lots=1.0,
        entry=2000.0,
        sl=1997.0,
        tp=2006.0,
        entry_atr=2.0,
        risk_distance=3.0,
        excursion=2000.0,
    )
    stop_bar = _bar(WED_12H + 900, 2000.0, 2001.0, 1996.0, 1998.0)
    hit_stop = roll_sim_position(
        pos,
        stop_bar,
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        time_stop_bars=1,
    )
    assert hit_stop.event == "sl"
    tp_bar = _bar(WED_12H + 900, 2000.0, 2006.5, 1999.0, 2005.0)
    hit_tp = roll_sim_position(
        pos,
        tp_bar,
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        time_stop_bars=1,
    )
    assert hit_tp.event == "tp"


def test_runner_replay_books_time_stop_close(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_simulate`` must close on the strategy's ``"time"`` event (roadmap 3.3).

    Regression for the P0 where the runner's replay only treated ``sl``/``tp``/
    ``flatten-close`` as closes: a time-stopped position never cleared, so the
    following real entry was dropped and its close booked against the phantom
    position — silently corrupting every time-stop variant's persisted trades.
    """
    _stub_long_from(monkeypatch, WED_12H)
    # Open at WED_12H; a flat bar, then two more flat bars (no SL/TP), with
    # time_stop_bars=3 so the third closed bar times the position out at close.
    path = _lead_in(WED_12H) + [
        _bar(WED_12H, 2000.0, 2001.0, 1999.5, 2000.0),
        _bar(WED_12H + 900, 2000.0, 2000.5, 1999.5, 2000.0),
        _bar(WED_12H + 1800, 2000.0, 2000.5, 1999.5, 2000.0),
        _bar(WED_12H + 2700, 2000.0, 2000.5, 1999.5, 2000.0),
    ]
    sparams = StrategyParams(time_stop_bars=3)
    decisions = _run_strategy(path, _cfg(), sparams=sparams)
    assert any(d.sim_event == "time" for d in decisions)
    trades, _ = _simulate(decisions, path, sparams, _cfg(), CostConfig(), EQUITY, _spec())
    # The one position closes exactly once (time stop), nothing is dropped.
    assert len(trades) == 1
    assert trades[0]["closedAt"] == (WED_12H + 2700) * 1000
    # Flat path: exit at the timeout bar's close, ~zero P&L before costs.
    assert trades[0]["exit"] == pytest.approx(2000.0, abs=1.0)


def test_runner_replay_partial_and_time_stop_same_bar() -> None:
    """A partial leg + a time stop on the same bar bank once, remainder once.

    Parity guard for the same class as :func:`test_runner_replay_books_time_stop_close`:
    when ``roll_sim_position`` returns ``event="time"`` carrying a scaled-out leg,
    the replay must bank the partial exactly once and close only the remainder.
    """
    # Long 1.0 lot at 2000, SL 1997 (1R = 3.0), TP far away at 2012. A bar whose
    # high reaches entry+1R (2003) but stays under TP, and with one closed bar
    # already held, times out with a half-scale at 1R.
    pos = SimPosition(
        direction="long",
        lots=1.0,
        entry=2000.0,
        sl=1997.0,
        tp=2012.0,
        entry_atr=2.0,
        risk_distance=3.0,
        excursion=2000.0,
        bars_held=0,
    )
    bar = _bar(WED_12H + 900, 2000.0, 2003.5, 1999.0, 2002.0)
    rolled = roll_sim_position(
        pos,
        bar,
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        partial_tp_fraction=0.5,
        partial_tp_at_r=1.0,
        time_stop_bars=1,
    )
    assert rolled.event == "time"
    assert rolled.position is None
    assert rolled.partial_lots == pytest.approx(0.5)
    assert rolled.exit_mid == bar.close

    # Replay it through the runner's decision path and check the money exactly.
    decision = DecisionRecord(
        bar_time=bar.time,
        bias="long",
        reasons=(),
        setup_direction=None,
        lots=0.0,
        veto_gate=None,
        flatten=False,
        sim_event="time",
        sim_open=False,
        trailing_sl=None,
        exit_mid=bar.close,
        partial_lots=0.5,
        partial_exit_mid=2003.0,
        kelly_pct=None,
    )
    open_bar = _bar(WED_12H, 2000.0, 2000.5, 1999.5, 2000.0)
    open_decision = DecisionRecord(
        bar_time=open_bar.time,
        bias="long",
        reasons=(),
        setup_direction="long",
        lots=1.0,
        veto_gate=None,
        flatten=False,
        sim_event="opened",
        sim_open=True,
        trailing_sl=1997.0,
        exit_mid=None,
        partial_lots=0.0,
        partial_exit_mid=None,
        kelly_pct=None,
    )
    path = [open_bar, bar]
    trades, _ = _simulate(
        [open_decision, decision],
        path,
        StrategyParams(
            partial_tp_fraction=0.5,
            partial_tp_at_r=1.0,
            time_stop_bars=1,
            time_stop_hold_min_r=None,
            time_stop_extended_bars=None,
        ),
        _cfg(),
        CostConfig(),
        EQUITY,
        _spec(),
    )
    assert len(trades) == 1
    costs = CostConfig()
    # Half scaled at 1R, half at the bar close; entry commission once, exit once
    # per leg (the partial pays its own, the remainder pays one).
    partial = sim_close_pnl("long", 0.5, 2000.0, 2003.0, costs, _spec(), commission_sides=1.0)
    remainder = sim_close_pnl("long", 0.5, 2000.0, 2002.0, costs, _spec())
    assert trades[0]["pnl"] == pytest.approx(partial + remainder)



# ---------------------------------------------------------------------------
# 1b. Same-direction post-loss cooldown (P1-3)
# ---------------------------------------------------------------------------


def test_backtest_blocks_same_direction_reentry_after_a_loss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_long_from(monkeypatch, WED_12H)
    path = _lead_in(WED_12H) + [
        _bar(WED_12H, 2000.0, 2000.5, 1999.5, 2000.0),  # open long (SL 1997)
        _bar(WED_12H + 900, 2000.0, 2000.5, 1996.0, 1997.0),  # -1R stop
        _bar(WED_12H + 1800, 1997.0, 1998.0, 1996.5, 1997.5),  # 15m: blocked
        _bar(WED_12H + 2700, 1997.5, 1998.5, 1997.0, 1998.0),  # 30m: allowed
    ]
    decisions = _run_strategy(
        path, _cfg(sameDirectionLossCooldownMinutes=20), sparams=StrategyParams()
    )
    by_time = _by_time(decisions)

    blocked = by_time[WED_12H + 1800]
    assert blocked.veto_gate == "post-loss-cooldown"
    assert blocked.sim_open is False

    allowed = by_time[WED_12H + 2700]
    assert allowed.veto_gate is None
    assert allowed.sim_event == "opened"


# ---------------------------------------------------------------------------
# 2. Default invariance: the all-``None`` book is the historical book
# ---------------------------------------------------------------------------


def _long_tp_path() -> list[Bar]:
    """Open at 2000, then a bar whose high clears the 2R target at 2006."""
    return _lead_in(WED_12H) + [
        _bar(WED_12H, 2000.0, 2000.5, 1999.5, 2000.0),
        _bar(WED_12H + 900, 2000.0, 2006.5, 1999.8, 2006.0),
    ]


def test_default_exit_book_matches_legacy_math(monkeypatch: pytest.MonkeyPatch) -> None:
    """No exit knobs set -> one all-in trade booked exactly as the old formulas."""
    _stub_long_from(monkeypatch, WED_12H)
    path = _long_tp_path()
    decisions = _run_strategy(path, _cfg())
    trades, _ = _simulate(decisions, path, StrategyParams(), _cfg(), CostConfig(), EQUITY, _spec())

    assert len(trades) == 1
    trade = trades[0]
    assert trade["direction"] == "long"
    lots = trade["lots"]
    entry_mid, exit_mid = 2000.0, 2006.0
    commission = CostConfig().commission_usd_per_side
    expected_pnl = (
        exit_fill_price(exit_mid, "long", CostConfig())
        - entry_fill_price(entry_mid, "long", CostConfig())
    ) * lots * 100.0 - 2 * commission
    assert trade["pnl"] == pytest.approx(expected_pnl)
    risk_usd = lots * trade["riskInputs"]["slDistance"] * 100.0
    assert trade["rMultiple"] == pytest.approx(expected_pnl / risk_usd)
    assert trade["outcome"] == "win"
    # The all-in trade record: entry size, one SL/TP pair, no scaled-out legs.
    assert trade["lots"] == pytest.approx(lots)
    assert trade["sl"] < trade["entry"] < trade["tp"]


def test_roll_default_args_match_explicit_none() -> None:
    pos = SimPosition(
        direction="long",
        lots=1.0,
        entry=2000.0,
        sl=1997.0,
        tp=2006.0,
        entry_atr=2.0,
        risk_distance=3.0,
        excursion=2000.0,
    )
    bar = _bar(WED_12H + 900, 2000.0, 2003.5, 1999.0, 2002.0)
    implicit = roll_sim_position(
        pos,
        bar,
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
    )
    explicit = roll_sim_position(
        pos,
        bar,
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        break_even_at_r=None,
        partial_tp_fraction=None,
        partial_tp_at_r=None,
    )
    assert implicit == explicit
    assert implicit.event is None
    assert implicit.partial_lots == 0.0


# ---------------------------------------------------------------------------
# 3. Partial TP: bank half at 1R, remainder scratches at break-even
# ---------------------------------------------------------------------------


def _by_time(decisions: list[DecisionRecord]) -> dict[int, DecisionRecord]:
    return {d.bar_time: d for d in decisions}


def test_partial_then_break_even_banks_half_and_scratches_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_long_from(monkeypatch, WED_12H)
    path = _lead_in(WED_12H) + [
        _bar(WED_12H, 2000.0, 2000.5, 1999.5, 2000.0),  # open @2000 (SL 1997, TP 2006)
        _bar(WED_12H + 900, 2000.0, 2003.5, 2000.2, 2003.0),  # >= 1R: partial + BE
        _bar(WED_12H + 1800, 2003.0, 2003.1, 1999.5, 2000.0),  # reversal takes BE 2000.10
    ]
    sparams = StrategyParams(break_even_at_r=1.0, partial_tp_fraction=0.5, partial_tp_at_r=1.0)
    decisions = _by_time(_run_strategy(path, _cfg(), sparams=sparams))
    opened = decisions[WED_12H]
    partial = decisions[WED_12H + 900]
    final = decisions[WED_12H + 1800]
    # Bar 1 scales out and stays open; bar 2 is the final leg.
    assert opened.sim_event == "opened"
    assert partial.sim_event == "partial"
    assert partial.partial_lots > 0.0
    assert partial.sim_open is True
    assert final.sim_event == "sl"
    assert final.exit_mid == pytest.approx(2000.10)
    assert final.sim_open is False

    trades, _ = _simulate(
        list(decisions.values()), path, sparams, _cfg(), CostConfig(), EQUITY, _spec()
    )
    assert len(trades) == 1
    trade = trades[0]
    lots = trade["lots"]
    partial_lots = partial.partial_lots
    final_lots = round(lots - partial_lots, 12)

    costs = CostConfig()
    partial_pnl = sim_close_pnl(
        "long", partial_lots, 2000.0, 2003.0, costs, _spec(), commission_sides=1.0
    )
    final_pnl = sim_close_pnl("long", final_lots, 2000.0, 2000.10, costs, _spec())
    assert trade["pnl"] == pytest.approx(partial_pnl + final_pnl)
    # Original risk basis: full entry size x the original stop distance.
    risk_usd = lots * trade["riskInputs"]["slDistance"] * 100.0
    assert trade["rMultiple"] == pytest.approx((partial_pnl + final_pnl) / risk_usd)
    # A banked half at +1R beats a full scratch at BE.
    assert trade["pnl"] > 0.0
    assert trade["outcome"] == "win"
    # Trade record still reports entry size + the final leg's exit.
    assert trade["lots"] == pytest.approx(lots)
    assert trade["exit"] == pytest.approx(exit_fill_price(2000.10, "long", costs))


def test_partial_off_position_only_scales_out_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second bar beyond 1R must not take a second partial."""
    _stub_long_from(monkeypatch, WED_12H)
    path = _lead_in(WED_12H) + [
        _bar(WED_12H, 2000.0, 2000.5, 1999.5, 2000.0),
        _bar(WED_12H + 900, 2000.0, 2003.5, 2000.2, 2003.0),  # partial #1
        _bar(WED_12H + 1800, 2003.0, 2004.5, 2002.0, 2004.0),  # still open, no 2nd partial
        _bar(WED_12H + 2700, 2004.0, 2006.5, 2003.0, 2006.0),  # 2R TP closes remainder
    ]
    sparams = StrategyParams(break_even_at_r=1.0, partial_tp_fraction=0.5, partial_tp_at_r=1.0)
    decisions = _run_strategy(path, _cfg(), sparams=sparams)
    partials = [d for d in decisions if d.partial_lots > 0.0]
    assert len(partials) == 1
    final = _by_time(decisions)[WED_12H + 2700]
    assert final.sim_event == "tp"
    assert final.partial_lots == 0.0
    assert final.sim_open is False


# ---------------------------------------------------------------------------
# 4. Break-even at R: stop moves before the target and a loser scratches
# ---------------------------------------------------------------------------


def test_break_even_at_r_scratches_a_would_be_loser(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_long_from(monkeypatch, WED_12H)
    path = _lead_in(WED_12H) + [
        _bar(WED_12H, 2000.0, 2000.5, 1999.5, 2000.0),  # open @2000
        _bar(WED_12H + 900, 2000.0, 2001.6, 2000.3, 2001.0),  # >= 0.5R -> stop to BE
        _bar(WED_12H + 1800, 2001.0, 2001.1, 1999.0, 2000.0),  # reversal hits BE, not -1R
    ]
    sparams = StrategyParams(break_even_at_r=0.5)
    decisions = _run_strategy(path, _cfg(), sparams=sparams)
    assert _by_time(decisions)[WED_12H + 900].trailing_sl == pytest.approx(2000.10)
    final = _by_time(decisions)[WED_12H + 1800]
    assert final.sim_event == "sl"
    assert final.exit_mid == pytest.approx(2000.10)
    assert final.exit_mid != pytest.approx(1997.0)  # not the original stop

    trades, _ = _simulate(decisions, path, sparams, _cfg(), CostConfig(), EQUITY, _spec())
    assert len(trades) == 1
    # Scratch: bounded by the BE buffer + costs, nowhere near the -1R the
    # original stop would have booked.
    assert abs(trades[0]["rMultiple"]) < 0.25


def test_break_even_disabled_without_threshold_keeps_original_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No threshold and trailing off -> the original -1R stop still stands."""
    _stub_long_from(monkeypatch, WED_12H)
    path = _lead_in(WED_12H) + [
        _bar(WED_12H, 2000.0, 2000.5, 1999.5, 2000.0),
        _bar(WED_12H + 900, 2000.0, 2003.5, 2000.3, 2003.0),
        _bar(WED_12H + 1800, 2003.0, 2003.1, 1996.0, 1997.0),
    ]
    decisions = _by_time(_run_strategy(path, _cfg()))
    assert decisions[WED_12H + 1800].sim_event == "sl"
    assert decisions[WED_12H + 1800].exit_mid == pytest.approx(1997.0)


# ---------------------------------------------------------------------------
# 5. rMultiple with a partial is total-P&L over the original risk basis
# ---------------------------------------------------------------------------


def test_simulate_r_multiple_uses_original_risk_basis(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_long_from(monkeypatch, WED_12H)
    path = _lead_in(WED_12H) + [
        _bar(WED_12H, 2000.0, 2000.5, 1999.5, 2000.0),
        _bar(WED_12H + 900, 2000.0, 2003.5, 2000.2, 2003.0),
        _bar(WED_12H + 2700, 2003.0, 2006.5, 2002.0, 2006.0),
    ]
    sparams = StrategyParams(partial_tp_fraction=0.5, partial_tp_at_r=1.0)
    decisions = _run_strategy(path, _cfg(), sparams=sparams)
    trades, _ = _simulate(decisions, path, sparams, _cfg(), CostConfig(), EQUITY, _spec())
    assert len(trades) == 1
    trade = trades[0]
    risk_usd = trade["lots"] * trade["riskInputs"]["slDistance"] * 100.0
    assert trade["rMultiple"] == pytest.approx(trade["pnl"] / risk_usd)


def test_short_partial_banks_into_total_pnl() -> None:
    pos = SimPosition(
        direction="short",
        lots=2.0,
        entry=2000.0,
        sl=2003.0,
        tp=1994.0,
        entry_atr=2.0,
        risk_distance=3.0,
        excursion=2000.0,
    )
    bar = _bar(WED_12H + 900, 2000.0, 2000.5, 1996.5, 1997.0)  # low clears 1R short (1997)
    roll = roll_sim_position(
        pos,
        bar,
        trailing_enabled=False,
        atr_trail_multiplier=2.0,
        break_even_buffer_points=10.0,
        point=0.01,
        partial_tp_fraction=0.5,
        partial_tp_at_r=1.0,
    )
    assert roll.event == "partial"
    assert roll.partial_lots == pytest.approx(1.0)
    assert roll.partial_exit_mid == pytest.approx(1997.0)
    assert roll.position is not None
    assert roll.position.open_lots == pytest.approx(1.0)
    assert roll.position.partial_taken is True


