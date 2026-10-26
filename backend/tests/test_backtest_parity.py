"""Direct-vs-Backtrader parity test (plan §12 parity row, §13 step 8).

Scripted H4/H1/M15 bar series are evaluated two ways and must produce
identical setup/sizing/flatten decisions:

* direct: naive per-bar window assembly under the closed-bar rule — a
  higher-TF bar joins the window only once it has closed (``open + timeframe
  <= trigger close``, where the M15 trigger bar closes at its open + 900 s,
  matching the live loop and :func:`app.backtest.bt_strategy._closed_upto`) —
  calling :mod:`app.strategy.detector` + :mod:`app.risk.engine` +
  :mod:`app.risk.trailing` + :func:`app.risk.session.should_flatten` inline;
* Backtrader: the same bars through :class:`BarFeed` + :class:`GoldStrategy`
  (record-only mode — no broker orders, so fills cannot perturb decisions).

The direct path deliberately re-derives the thin strategy glue (window
assembly, sim roll/open/flatten transitions) instead of importing it, so the
test pins the plumbing, not a function against itself. The shared indicator /
sizing / trailing / session logic is identical by construction on both paths.
"""

from __future__ import annotations

import pathlib
from datetime import UTC, datetime

import backtrader as bt
import pytest

from app.backtest.adapter import FixedPerSideCommission, apply_costs, make_feed
from app.backtest.bt_strategy import DecisionRecord, GoldStrategy
from app.backtest.costs import CostConfig, entry_fill_price, exit_fill_price
from app.broker.base import Bar, PositionData, SymbolSpec
from app.risk.engine import (
    TradeIdea,
    drawdown_cooldown_until,
    resolve_drawdown_state,
    sl_distance_from_atr,
    tp_distance,
)
from app.risk.engine import evaluate as evaluate_risk
from app.risk.kelly import KellyTrade, kelly_risk_pct
from app.risk.session import should_flatten
from app.risk.trailing import compute_trailing_stop
from app.strategy.detector import evaluate as evaluate_detector
from app.strategy.params import StrategyParams
from app.timeframes import TIMEFRAME_SECONDS

EQUITY = 100_000.0
FLAT_TIME = "21:45"

WED_START = int(datetime(2026, 9, 16, 12, 0, tzinfo=UTC).timestamp())
FRI_START = int(datetime(2026, 9, 18, 16, 0, tzinfo=UTC).timestamp())


def _bar(t: int, o: float, h: float, lo: float, c: float) -> Bar:
    return Bar(time=t, open=o, high=h, low=lo, close=c, volume=1)


def _h4_long(end: int) -> list[Bar]:
    """60 rising H4 bars ending at ``end`` (long EMA bias, closes ~2000-2118)."""
    bars: list[Bar] = []
    prev = 1998.0
    for i in range(60):
        c = 2000.0 + i * 2.0
        bars.append(_bar(end - (59 - i) * 14400, prev, max(prev, c) + 1.5, min(prev, c) - 1.5, c))
        prev = c
    return bars


def _h1_span(end: int, lo: float = 1995.0, hi: float = 2005.0) -> list[Bar]:
    """65-bar H1 sawtooth spanning [lo, hi] (same shape as detector tests)."""
    bars: list[Bar] = []
    prev = lo
    for i in range(65):
        frac = abs(((i % 20) - 10) / 10)
        c = lo + (hi - lo) * frac
        bars.append(_bar(end - (64 - i) * 3600, prev, max(prev, c) + 1.0, min(prev, c) - 1.0, c))
        prev = c
    return bars


def _m15_alt(start: int, n: int = 16, base: float = 2000.0) -> list[Bar]:
    """Alternating M15 bars (RSI-14 over them is exactly 50, no rejection)."""
    bars: list[Bar] = []
    prev = base
    for i in range(n):
        c = prev + (1.0 if i % 2 == 0 else -1.0)
        bars.append(_bar(start + i * 900, prev, max(prev, c) + 1.0, min(prev, c) - 1.0, c))
        prev = c
    return bars


def _trigger_long(t: int, prev_close: float = 2000.0) -> Bar:
    """Bullish rejection trigger: lower wick 60% of range, close in top half."""
    return _bar(t, prev_close - 0.2, prev_close + 1.0, prev_close - 2.0, prev_close + 0.2)


def _drift_down(t: int, prev_close: float) -> Bar:
    """Bearish-tilt doji: bearish rejection only, no SL/TP-scale move."""
    return _bar(t, prev_close, prev_close + 0.7, prev_close - 0.1, prev_close - 0.2)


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


def _cfg() -> dict[str, object]:
    return {
        "riskPerTradePct": 1.0,
        "dailyLossCapPct": 4.0,
        "drawdownGatePct": 5.0,
        "openRiskCapPct": 3.0,
        "maxPositionPct": 1000.0,
        "kellyFraction": 0.25,
        "atrPeriod": 14,
        "coolingOffHours": 24,
        "trailingStopEnabled": False,
        # This parity fixture pins the 21:45 flatten/21:30 cutoff mechanism;
        # the shipped defaults moved earlier in the P0-1 weekend fix.
        "fridayEntryCutoffGMT": "21:30",
        "weekendFlatTimeGMT": "21:45 Friday",
    }


def _wed_series() -> tuple[list[Bar], list[Bar], list[Bar]]:
    m15 = _m15_alt(WED_START)  # 16 bars, 12:00-15:45, ends back at 2000.0
    m15.append(_trigger_long(WED_START + 16 * 900))  # 16:00 trigger
    return _h4_long(WED_START), _h1_span(WED_START), m15


def _wed_leak_series() -> tuple[list[Bar], list[Bar], list[Bar]]:
    """Wednesday series + one H4 crash bar opening at the trigger's open time.

    The crash bar opens when the trigger M15 bar opens (16:00) and closes at
    open + H4 span (20:00) — future price at the trigger close (16:15). The
    closed-bar rule hides it; the old open-time rule (``b.time <= bar.time``)
    would leak its close into the detector and flip the H4 EMA bias.
    """
    h4, h1, m15 = _wed_series()
    prev_close = h4[-1].close  # crash bar opens at the previous close (2118.0)
    h4.append(
        _bar(
            WED_START + TIMEFRAME_SECONDS["H4"],
            prev_close,
            prev_close + 1.5,
            1904.0,
            1905.0,
        )
    )
    return h4, h1, m15


def _fri_series() -> tuple[list[Bar], list[Bar], list[Bar]]:
    m15 = _m15_alt(FRI_START)  # 16:00-19:45
    m15.append(_trigger_long(FRI_START + 16 * 900))  # 20:00 trigger (pre-cutoff)
    prev = 2000.2
    for i in range(17, 24):  # 20:15-21:45, flatten fires on the last bar
        bar = _drift_down(FRI_START + i * 900, prev)
        m15.append(bar)
        prev = bar.close
    return _h4_long(FRI_START), _h1_span(FRI_START), m15


def _direct_decisions(
    h4: list[Bar],
    h1: list[Bar],
    m15: list[Bar],
    sparams: StrategyParams,
    cfg: dict[str, object],
    spec: SymbolSpec,
) -> list[DecisionRecord]:
    """Independent oracle: naive windows + shared modules, inline sim glue.

    Mirrors the strategy's gate/Kelly/session/exit plumbing step for step
    (UTC-day baseline, running peak, Kelly over simulated closes, explicit
    ``paused=False``, drawdown cooldown, recorded exit levels) so the test
    pins the plumbing instead of a function against itself.
    """
    records: list[DecisionRecord] = []
    sim: dict[str, object] | None = None
    costs = CostConfig()
    realized = 0.0
    peak = EQUITY
    prev_equity = EQUITY
    day_key = None
    day_baseline = EQUITY
    cooldown_until = None
    closed: list[KellyTrade] = []
    for i, bar in enumerate(m15):
        m15w = m15[: i + 1]
        # A higher-TF bar enters only once closed: open + span <= M15 open + 900.
        h1w = [b for b in h1 if b.time + TIMEFRAME_SECONDS["H1"] <= bar.time + 900]
        h4w = [b for b in h4 if b.time + TIMEFRAME_SECONDS["H4"] <= bar.time + 900]
        ts = datetime.fromtimestamp(bar.time, tz=UTC)
        outcome = evaluate_detector(h4w, h1w, m15w, sparams)
        unreal = 0.0
        if sim is not None:
            diff = bar.close - float(sim["entry"])
            if sim["direction"] == "short":
                diff = -diff
            unreal = diff * float(sim["lots"]) * spec.contract_size
        equity_now = EQUITY + realized + unreal
        if day_key is None:
            day_key = ts.date()
            day_baseline = EQUITY
        elif ts.date() != day_key:
            day_key = ts.date()
            day_baseline = prev_equity
        peak, cooldown_until = resolve_drawdown_state(ts, equity_now, peak, cooldown_until)
        peak = max(peak, equity_now)
        kelly_pct = kelly_risk_pct(
            closed,
            kelly_fraction=float(cfg["kellyFraction"]),
            risk_cap_pct=float(cfg["riskPerTradePct"]),
            now_ms=bar.time * 1000,
        )
        positions = (
            [
                PositionData(
                    ticket=1,
                    symbol=spec.symbol,
                    side=str(sim["direction"]),  # type: ignore[arg-type]
                    volume=float(sim["lots"]),
                    price_open=float(sim["entry"]),
                    sl=float(sim["sl"]),
                    tp=float(sim["tp"]),
                    time_ms=bar.time * 1000,
                    profit=0.0,
                    swap=0.0,
                )
            ]
            if sim is not None
            else []
        )
        atr_value = outcome.atr
        direction = None
        entry_price = None
        sl_dist = 0.0
        lots = 0.0
        veto_gate = None
        setup = outcome.setup
        if setup is not None and atr_value is not None:
            direction = setup.direction
            entry_price = setup.trigger_price
            sl_dist = sl_distance_from_atr(atr_value, cfg)
            sizing = evaluate_risk(
                TradeIdea(sl_distance=sl_dist, price=entry_price, direction=direction),
                equity=equity_now,
                config=cfg,
                spec=spec,
                now=ts,
                day_baseline=day_baseline,
                peak_equity=peak,
                positions=positions,
                specs={spec.symbol: spec},
                paused=False,
                blocked_windows=(),
                kelly_pct=kelly_pct,
                drawdown_cooldown_until=cooldown_until,
            )
            if sizing.veto is None:
                lots = sizing.lots
            else:
                veto_gate = sizing.veto.gate
                if veto_gate == "drawdown" and isinstance(
                    sizing.veto.observed, (int, float)
                ):
                    cooldown_until = drawdown_cooldown_until(ts, cfg)
        flatten = should_flatten(ts, flat_time=FLAT_TIME)

        event = None
        exit_mid = None

        def _close_net(snapshot: dict[str, object], exit_level: float) -> float:
            side = str(snapshot["direction"])
            entry_fill = entry_fill_price(float(snapshot["entry"]), side, costs)  # type: ignore[arg-type]
            exit_fill = exit_fill_price(exit_level, side, costs)  # type: ignore[arg-type]
            gross = exit_fill - entry_fill
            if side == "short":
                gross = -gross
            return (
                gross * float(snapshot["lots"]) * spec.contract_size
                - 2 * costs.commission_usd_per_side
            )

        if sim is not None:
            sim_dir = sim["direction"]
            if sim_dir == "long":
                excursion = max(float(sim["excursion"]), bar.high)
                stop = compute_trailing_stop(
                    entry=float(sim["entry"]),
                    current=bar.close,
                    direction="long",
                    entry_atr=float(sim["entry_atr"]),
                    excursion=excursion,
                    enabled=False,
                    sl_distance=float(sim["risk"]),
                    current_sl=float(sim["sl"]),
                )
                stop = stop if stop is not None else float(sim["sl"])
                sim = {**sim, "excursion": excursion, "sl": stop}
                if bar.low <= stop:
                    pnl = _close_net(sim, stop)
                    realized += pnl
                    closed.append(
                        KellyTrade(pnl=pnl, closed_at_ms=bar.time * 1000)
                    )
                    sim, event, exit_mid = None, "sl", stop
                elif bar.high >= float(sim["tp"]):
                    target = float(sim["tp"])
                    pnl = _close_net(sim, target)
                    realized += pnl
                    closed.append(
                        KellyTrade(pnl=pnl, closed_at_ms=bar.time * 1000)
                    )
                    sim, event, exit_mid = None, "tp", target
            else:
                excursion = min(float(sim["excursion"]), bar.low)
                stop = compute_trailing_stop(
                    entry=float(sim["entry"]),
                    current=bar.close,
                    direction="short",
                    entry_atr=float(sim["entry_atr"]),
                    excursion=excursion,
                    enabled=False,
                    sl_distance=float(sim["risk"]),
                    current_sl=float(sim["sl"]),
                )
                stop = stop if stop is not None else float(sim["sl"])
                sim = {**sim, "excursion": excursion, "sl": stop}
                if bar.high >= stop:
                    pnl = _close_net(sim, stop)
                    realized += pnl
                    closed.append(
                        KellyTrade(pnl=pnl, closed_at_ms=bar.time * 1000)
                    )
                    sim, event, exit_mid = None, "sl", stop
                elif bar.low <= float(sim["tp"]):
                    target = float(sim["tp"])
                    pnl = _close_net(sim, target)
                    realized += pnl
                    closed.append(
                        KellyTrade(pnl=pnl, closed_at_ms=bar.time * 1000)
                    )
                    sim, event, exit_mid = None, "tp", target
        if flatten and sim is not None and event is None:
            pnl = _close_net(sim, bar.close)
            realized += pnl
            closed.append(KellyTrade(pnl=pnl, closed_at_ms=bar.time * 1000))
            sim, event, exit_mid = None, "flatten-close", bar.close
        if (
            sim is None
            and event is None
            and not flatten
            and entry_price is not None
            and direction is not None
            and atr_value is not None
            and veto_gate is None
            and lots > 0.0
        ):
            tp_dist = tp_distance(sl_dist, cfg)
            if direction == "long":
                stop, target = entry_price - sl_dist, entry_price + tp_dist
            else:
                stop, target = entry_price + sl_dist, entry_price - tp_dist
            sim = {
                "direction": direction,
                "lots": lots,
                "entry": entry_price,
                "sl": stop,
                "tp": target,
                "entry_atr": atr_value,
                "risk": sl_dist,
                "excursion": entry_price,
            }
            event = "opened"
        post_unreal = 0.0
        if sim is not None:
            post_diff = bar.close - float(sim["entry"])
            if sim["direction"] == "short":
                post_diff = -post_diff
            post_unreal = post_diff * float(sim["lots"]) * spec.contract_size
        prev_equity = EQUITY + realized + post_unreal
        peak = max(peak, prev_equity)
        records.append(
            DecisionRecord(
                bar_time=bar.time,
                bias=outcome.bias,
                reasons=tuple(outcome.reasons),
                setup_direction=direction,
                lots=lots,
                veto_gate=veto_gate,
                flatten=flatten,
                sim_event=event,
                sim_open=sim is not None,
                trailing_sl=float(sim["sl"]) if sim is not None else None,
                exit_mid=exit_mid,
                kelly_pct=kelly_pct,
            )
        )
    return records


def _bt_decisions(
    h4: list[Bar],
    h1: list[Bar],
    m15: list[Bar],
    sparams: StrategyParams,
    cfg: dict[str, object],
    spec: SymbolSpec,
) -> list[DecisionRecord]:
    cerebro = bt.Cerebro()
    cerebro.adddata(make_feed(m15), name="M15")  # primary clock first
    cerebro.adddata(make_feed(h1), name="H1")
    cerebro.adddata(make_feed(h4), name="H4")
    apply_costs(cerebro, CostConfig())
    cerebro.addstrategy(
        GoldStrategy,
        m15_bars=m15,
        h1_bars=h1,
        h4_bars=h4,
        strategy_params=sparams,
        risk_config=cfg,
        spec=spec,
        equity=EQUITY,
        blocked_windows=(),
        flat_time=FLAT_TIME,
        trade_enabled=False,
    )
    (strat,) = cerebro.run()
    return list(strat.decisions)


# ---------------------------------------------------------------------------
# Parity
# ---------------------------------------------------------------------------


def test_parity_wednesday_setup_and_sizing() -> None:
    sparams, cfg, spec = StrategyParams(), _cfg(), _spec()
    h4, h1, m15 = _wed_series()
    direct = _direct_decisions(h4, h1, m15, sparams, cfg, spec)
    via_bt = _bt_decisions(h4, h1, m15, sparams, cfg, spec)
    assert via_bt == direct  # identical setup/sizing decisions bar-for-bar
    assert len(via_bt) == len(m15)  # every M15 close produced exactly one decision
    # Grounded: silence on alt bars, one long setup with real size on the trigger.
    assert all(r.setup_direction is None for r in via_bt[:-1])
    last = via_bt[-1]
    assert last.setup_direction == "long"
    assert last.bias == "long"
    assert last.reasons == ("setup-ok",)
    assert last.veto_gate is None
    assert last.lots == 2.22
    assert last.sim_event == "opened"
    assert last.flatten is False


def test_parity_friday_flatten_closes_sim() -> None:
    sparams, cfg, spec = StrategyParams(), _cfg(), _spec()
    h4, h1, m15 = _fri_series()
    direct = _direct_decisions(h4, h1, m15, sparams, cfg, spec)
    via_bt = _bt_decisions(h4, h1, m15, sparams, cfg, spec)
    assert via_bt == direct
    assert len(via_bt) == len(m15)
    # Trigger bar opens the sim; the 21:45 bar flattens it — both paths agree.
    opened = next(r for r in via_bt if r.sim_event == "opened")
    assert opened.setup_direction == "long"
    assert opened.lots == 2.22
    final = via_bt[-1]
    assert final.flatten is True
    assert final.sim_event == "flatten-close"
    assert final.sim_open is False
    assert all(not r.flatten for r in via_bt[:-1])


def test_parity_h4_decoy_bar_opening_at_trigger_hidden() -> None:
    """Parity holds when an H4 bar opens exactly at the trigger's open time.

    The decoy crash bar closes at 20:00 — after the trigger close (16:15) —
    so the closed-bar rule hides its still-future close and the long setup
    fires untouched (grounded below). Reverting the closed-bar rule to the
    old open-time slice (``b.time <= bar.time``) leaks the decoy into the
    window, flipping the bias to neutral, which then fails this test on every
    side: parity (``via_bt == direct``, whose oracle encodes the closed-bar
    rule) and the grounded long assertions (a double revert flips both paths
    to neutral).
    """
    sparams, cfg, spec = StrategyParams(), _cfg(), _spec()
    h4, h1, m15 = _wed_leak_series()
    trigger = m15[-1]
    direct = _direct_decisions(h4, h1, m15, sparams, cfg, spec)
    via_bt = _bt_decisions(h4, h1, m15, sparams, cfg, spec)
    assert via_bt == direct  # identical decisions despite the forming decoy bar
    assert len(via_bt) == len(m15)
    last = via_bt[-1]
    assert last.bias == "long"  # grounded: the decoy is invisible to both paths
    assert last.setup_direction == "long"
    assert last.reasons == ("setup-ok",)
    assert last.veto_gate is None
    assert last.lots == 2.22
    assert last.sim_event == "opened"
    assert last.flatten is False
    # Sensitivity: the old-rule H4 slice leaks the decoy and flips the bias,
    # so a regression cannot keep this case passing silently.
    leaked_h4 = [b for b in h4 if b.time <= trigger.time]
    assert evaluate_detector(leaked_h4, h1, m15, sparams).bias == "neutral"
    assert evaluate_detector(h4[:-1], h1, m15, sparams).bias == "long"


# ---------------------------------------------------------------------------
# Adapter units + Backtrader isolation (plan §4 hard rule)
# ---------------------------------------------------------------------------


def test_make_feed_rejects_empty() -> None:
    with pytest.raises(ValueError):
        make_feed([])


def test_apply_costs_registers_slippage_and_commission() -> None:
    cerebro = bt.Cerebro()
    cerebro.adddata(make_feed(_m15_alt(WED_START, n=2)))
    apply_costs(cerebro, CostConfig(spread_usd=0.50, commission_usd_per_side=1.0))
    infos = cerebro.broker.comminfo
    assert any(
        isinstance(info, FixedPerSideCommission) and info.p.commission_per_side == 1.0
        for info in infos.values()
    )


def test_backtrader_imports_are_isolated_to_adapter_and_strategy() -> None:
    backend = pathlib.Path(__file__).resolve().parent.parent
    offenders = []
    for path in (backend / "app").rglob("*.py"):
        # Plan §4 hard rule: only adapter.py (Cerebro bootstrap) and
        # bt_strategy.py (the strategy class) may import backtrader. The
        # runner drives runs through adapter.run_cerebro, never directly.
        if path.name in ("adapter.py", "bt_strategy.py"):
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("import backtrader") or stripped.startswith("from backtrader"):
                offenders.append(path.name)
                break
    assert offenders == []
