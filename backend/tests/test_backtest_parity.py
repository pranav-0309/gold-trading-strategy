"""Direct-vs-Backtrader parity test (plan §12 parity row, §13 step 8).

Scripted H4/H1/M15 bar series are evaluated two ways and must produce
identical setup/sizing/flatten decisions:

* direct: naive per-bar window assembly (``[b for b in h1 if b.time <= t]``)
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
from app.backtest.costs import CostConfig
from app.broker.base import Bar, SymbolSpec
from app.risk.engine import TradeIdea, sl_distance_from_atr, tp_distance
from app.risk.engine import evaluate as evaluate_risk
from app.risk.session import should_flatten
from app.risk.trailing import compute_trailing_stop
from app.strategy.detector import evaluate as evaluate_detector
from app.strategy.params import StrategyParams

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
    }


def _wed_series() -> tuple[list[Bar], list[Bar], list[Bar]]:
    m15 = _m15_alt(WED_START)  # 16 bars, 12:00-15:45, ends back at 2000.0
    m15.append(_trigger_long(WED_START + 16 * 900))  # 16:00 trigger
    return _h4_long(WED_START), _h1_span(WED_START), m15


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
    """Independent oracle: naive windows + shared modules, inline sim glue."""
    records: list[DecisionRecord] = []
    sim: dict[str, object] | None = None
    for i, bar in enumerate(m15):
        m15w = m15[: i + 1]
        h1w = [b for b in h1 if b.time <= bar.time]
        h4w = [b for b in h4 if b.time <= bar.time]
        ts = datetime.fromtimestamp(bar.time, tz=UTC)
        outcome = evaluate_detector(h4w, h1w, m15w, sparams)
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
                equity=EQUITY,
                config=cfg,
                spec=spec,
                now=ts,
                blocked_windows=(),
            )
            if sizing.veto is None:
                lots = sizing.lots
            else:
                veto_gate = sizing.veto.gate
        flatten = should_flatten(ts, flat_time=FLAT_TIME)

        event = None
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
                    sim, event = None, "sl"
                elif bar.high >= float(sim["tp"]):
                    sim, event = None, "tp"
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
                    sim, event = None, "sl"
                elif bar.low <= float(sim["tp"]):
                    sim, event = None, "tp"
        if flatten and sim is not None and event is None:
            sim, event = None, "flatten-close"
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
