"""Post-hoc study: does a NY opening-range day-type filter improve the core strategy?

Reads a completed ``backtest_runs`` document plus stored M15 bars. The filter is
applied only to trades opened at/after 10:00 America/New_York, i.e. after the
09:30-10:00 range is complete, so there is no lookahead. Nothing in the live
path is touched.

Usage (from ``backend/``)::

    uv run python scripts/orb_indicator_study.py [run_id]

The default run is the full-history, risk-0.5, 16-bar-time-stop detector run.
"""

from __future__ import annotations

import asyncio
import json
import random
import statistics
import sys
from collections import defaultdict
from datetime import date, datetime, time, timezone
from typing import Any
from zoneinfo import ZoneInfo

from pymongo import AsyncMongoClient

from app.settings import Settings

NY = ZoneInfo("America/New_York")
SYMBOL = "XAUUSD-VIP"
DEFAULT_RUN = "325d1f8103a0475692fb741ee5f4fa7b"
DRAWS = 2000
SEED = 20261028


def _ms(value: int) -> datetime:
    seconds = value / 1000.0 if value > 10_000_000_000 else float(value)
    return datetime.fromtimestamp(seconds, timezone.utc)


def _ny(value: int) -> datetime:
    return _ms(value).astimezone(NY)


def _trade_day(trade: dict[str, Any]) -> date:
    return _ny(trade["openedAt"]).date()


def _filterable(trade: dict[str, Any]) -> bool:
    """Only trades opened after the 10:00 ET range is complete can use it."""
    return _ny(trade["openedAt"]).time() >= time(10, 0)


async def _load(db: Any, run_id: str) -> tuple[dict[date, dict[str, Any]], list[dict[str, Any]]]:
    cursor = (
        db.ticks_ohlc.find({"symbol": SYMBOL, "timeframe": "M15"})
        .sort("time", 1)
    )
    bars = await cursor.to_list(length=None)
    by_day: dict[date, dict[tuple[int, int], dict[str, Any]]] = defaultdict(dict)
    for bar in bars:
        stamp = _ms(bar["time"] * 1000).astimezone(NY)
        by_day[stamp.date()][(stamp.hour, stamp.minute)] = bar

    days: dict[date, dict[str, Any]] = {}
    widths: list[float] = []
    for day in sorted(by_day):
        session = by_day[day]
        orb_bars = [session[key] for key in ((9, 30), (9, 45)) if key in session]
        if len(orb_bars) < 2:
            continue
        high = max(bar["high"] for bar in orb_bars)
        low = min(bar["low"] for bar in orb_bars)
        width = high - low

        prior = sorted((key, bar) for key, bar in session.items() if key < (10, 0))
        trs: list[float] = []
        previous_close: float | None = None
        for _, bar in prior[-14:]:
            tr = bar["high"] - bar["low"]
            if previous_close is not None:
                tr = max(tr, abs(bar["high"] - previous_close), abs(bar["low"] - previous_close))
            trs.append(tr)
            previous_close = bar["close"]
        atr = statistics.mean(trs) if len(trs) >= 10 else None
        pct = (
            sum(1 for prior_width in widths[-20:] if prior_width < width) / len(widths[-20:])
            if widths
            else None
        )
        days[day] = {
            "high": high,
            "low": low,
            "width": width,
            "atr": atr,
            "pct": pct,
            "ratio": width / atr if atr else None,
        }
        widths.append(width)

    run = await db.backtest_runs.find_one({"status": "complete", "_id": run_id})
    if run is None:
        raise SystemExit(f"run not found: {run_id}")
    trades = [trade for trade in (run.get("trades") or []) if trade.get("rMultiple") is not None]
    return days, trades


def _metrics(trades: list[dict[str, Any]], scale: dict[str, float] | None = None) -> dict[str, Any]:
    rows: list[tuple[dict[str, Any], float]] = []
    for trade in trades:
        factor = 1.0 if scale is None else scale.get(trade["id"], 1.0)
        if factor > 0:
            rows.append((trade, factor))
    if not rows:
        return {"n": 0, "netR": 0.0, "expectancy": 0.0, "winRate": 0.0, "pf": 0.0,
                "maxDdR": 0.0, "netPnl": 0.0}
    rs = [trade["rMultiple"] * factor for trade, factor in rows]
    positive = sum(value for value in rs if value > 0)
    negative = abs(sum(value for value in rs if value < 0))
    equity = peak = max_dd = 0.0
    for trade, factor in sorted(rows, key=lambda row: row[0].get("closedAt", 0)):
        equity += trade["rMultiple"] * factor
        peak = max(peak, equity)
        max_dd = min(max_dd, equity - peak)
    return {
        "n": len(rs),
        "netR": round(sum(rs), 2),
        "expectancy": round(sum(rs) / len(rs), 4),
        "winRate": round(sum(1 for value in rs if value > 0) / len(rs), 4),
        "pf": round(positive / negative, 3) if negative else float("inf"),
        "maxDdR": round(max_dd, 2),
        "netPnl": round(sum(trade["pnl"] * factor for trade, factor in rows), 2),
    }


def _scaled(
    trades: list[dict[str, Any]],
    predicate: Any,
    factor: float,
) -> dict[str, float]:
    return {
        trade["id"]: factor
        for trade in trades
        if _filterable(trade) and predicate(_trade_day(trade))
    }


def _fmt(metrics: dict[str, Any]) -> str:
    return (
        f"n={metrics['n']:4d}  netR={metrics['netR']:8.1f}  "
        f"exp={metrics['expectancy']:+.3f}  win={metrics['winRate']:.1%}  "
        f"PF={metrics['pf']:.2f}  maxDD={metrics['maxDdR']:.1f}R  "
        f"pnl=${metrics['netPnl']:,.0f}"
    )


def _random_control(
    trades: list[dict[str, Any]],
    eligible: list[date],
    chosen_count: int,
    factor: float,
    rng: random.Random,
) -> list[dict[str, float]]:
    draws: list[dict[str, float]] = []
    for _ in range(DRAWS):
        picked = set(rng.sample(eligible, chosen_count))
        scale = {
            trade["id"]: factor
            for trade in trades
            if _filterable(trade) and _trade_day(trade) in picked
        }
        draws.append(_metrics(trades, scale))
    return draws


def _pct_rank(values: list[float], actual: float) -> float:
    """Share of random draws at least as good as the real result."""
    return sum(1 for value in values if value >= actual) / len(values)


def _report(
    title: str,
    trades: list[dict[str, Any]],
    days: dict[date, dict[str, Any]],
    baseline: dict[str, Any],
    real: dict[str, Any],
    control: list[dict[str, Any]],
    affected_days: int,
    affected_trades: int,
) -> None:
    control_net = sorted(item["netR"] for item in control)
    control_pf = sorted(item["pf"] for item in control)
    print(f"\n## {title}")
    print(f"  affected: {affected_days} days, {affected_trades} trades")
    print(f"  baseline : {_fmt(baseline)}")
    print(f"  filter   : {_fmt(real)}")
    print(
        "  delta    : netR {delta:+.1f}  PF {pf_delta:+.2f}  "
        "maxDD {dd_delta:+.1f}R".format(
            delta=real["netR"] - baseline["netR"],
            pf_delta=real["pf"] - baseline["pf"],
            dd_delta=real["maxDdR"] - baseline["maxDdR"],
        )
    )
    if not control:
        return
    print(
        "  random   : netR median {median:+.1f} (5-95% {low:+.1f}..{high:+.1f}), "
        "p={p:.3f} | PF median {pf_median:.2f}, p={pf_p:.3f}".format(
            median=statistics.median(control_net),
            low=control_net[int(0.05 * len(control_net))],
            high=control_net[int(0.95 * len(control_net))],
            p=_pct_rank([item["netR"] for item in control], real["netR"]),
            pf_median=statistics.median(control_pf),
            pf_p=_pct_rank([item["pf"] for item in control], real["pf"]),
        )
    )


async def main() -> None:
    run_id = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_RUN
    settings = Settings()
    client = AsyncMongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=3000)
    db = client[settings.mongodb_db]
    days, trades = await _load(db, run_id)
    await client.close()

    baseline = _metrics(trades)
    filterable = [trade for trade in trades if _filterable(trade)]
    eligible_days = sorted({_trade_day(trade) for trade in filterable if _trade_day(trade) in days})

    print(f"trades={len(trades)}  bar-days={len(days)}  filterable={len(filterable)}")
    print(f"baseline: {_fmt(baseline)}")
    print(f"eligible days after 10:00 ET: {len(eligible_days)}")

    rng = random.Random(SEED)

    def narrow(cut: float) -> Any:
        return lambda day: (days.get(day) or {}).get("pct") is not None and days[day]["pct"] <= cut

    for cut in (0.20, 0.30, 0.40):
        predicate = narrow(cut)
        affected_days = [day for day in eligible_days if predicate(day)]
        scale_skip = _scaled(trades, predicate, 0.0)
        scale_half = _scaled(trades, predicate, 0.5)
        affected_trades = len(scale_skip)
        control = _random_control(trades, eligible_days, len(affected_days), 0.0, rng)
        _report(
            f"skip narrow days (bottom {cut:.0%} of prior 20 ORB widths)",
            trades,
            days,
            baseline,
            _metrics(trades, scale_skip),
            control,
            len(affected_days),
            affected_trades,
        )
        if cut == 0.30:
            control_half = _random_control(trades, eligible_days, len(affected_days), 0.5, rng)
            _report(
                "half risk on narrow days (bottom 30%)",
                trades,
                days,
                baseline,
                _metrics(trades, scale_half),
                control_half,
                len(affected_days),
                affected_trades,
            )

    # Inverse control: skip or halve the WIDE days. If this helps just as much,
    # the "narrow" story is not doing the work.
    wide = lambda day: (days.get(day) or {}).get("pct") is not None and days[day]["pct"] >= 0.70
    wide_days = [day for day in eligible_days if wide(day)]
    _report(
        "skip wide days (top 30%, inverse control)",
        trades,
        days,
        baseline,
        _metrics(trades, _scaled(trades, wide, 0.0)),
        [],
        len(wide_days),
        len(_scaled(trades, wide, 0.0)),
    )
    _report(
        "half risk on wide days (inverse control)",
        trades,
        days,
        baseline,
        _metrics(trades, _scaled(trades, wide, 0.5)),
        [],
        len(wide_days),
        len(_scaled(trades, wide, 0.5)),
    )

    # ATR-ratio thresholds (range width / ATR14 at 10:00 ET).
    print("\n## ATR-ratio thresholds (width / ATR14)")
    for cut in (1.0, 1.5, 2.0, 2.5, 3.0):
        predicate = lambda day, c=cut: (days.get(day) or {}).get("ratio") is not None and days[day]["ratio"] <= c
        affected_days = [day for day in eligible_days if predicate(day)]
        scale_skip = _scaled(trades, predicate, 0.0)
        scale_half = _scaled(trades, predicate, 0.5)
        skip = _metrics(trades, scale_skip)
        half = _metrics(trades, scale_half)
        print(
            f"  <= {cut:.1f}x: {len(affected_days):3d} days, {len(scale_skip):4d} trades | "
            f"skip netR {skip['netR'] - baseline['netR']:+.1f} PF {skip['pf']:.2f} "
            f"pnl {skip['netPnl'] - baseline['netPnl']:+,.0f} | "
            f"half netR {half['netR'] - baseline['netR']:+.1f} PF {half['pf']:.2f}"
        )

    print("\n## ATR-ratio grid (skip days at/below the cut)")
    for cut in [round(1.0 + 0.1 * step, 1) for step in range(11)]:
        predicate = lambda day, c=cut: (days.get(day) or {}).get("ratio") is not None and days[day]["ratio"] <= c
        result = _metrics(trades, _scaled(trades, predicate, 0.0))
        print(
            f"  <= {cut:.1f}x: {result['n']:4d} trades | "
            f"netR {result['netR']:7.1f} (delta {result['netR'] - baseline['netR']:+6.1f}) | "
            f"PF {result['pf']:.3f} | maxDD {result['maxDdR']:6.1f}R | "
            f"pnl {result['netPnl'] - baseline['netPnl']:+8,.0f}"
        )

    # Walk-forward: pick the best cut on the first half, apply it to the second.
    print("\n## Walk-forward threshold selection (range/ATR)")
    halves = {
        "train 2024-02..2025-05": [trade for trade in trades if _trade_day(trade) < date(2025, 6, 1)],
        "test  2025-06..2026-10": [trade for trade in trades if _trade_day(trade) >= date(2025, 6, 1)],
    }
    train = halves["train 2024-02..2025-05"]
    test = halves["test  2025-06..2026-10"]
    best_cut, best_delta = None, float("-inf")
    for cut in [round(1.0 + 0.1 * step, 1) for step in range(11)]:
        predicate = lambda day, c=cut: (days.get(day) or {}).get("ratio") is not None and days[day]["ratio"] <= c
        delta = _metrics(train, _scaled(train, predicate, 0.0))["netR"] - _metrics(train)["netR"]
        if delta > best_delta:
            best_cut, best_delta = cut, delta
    predicate = lambda day, c=best_cut: (days.get(day) or {}).get("ratio") is not None and days[day]["ratio"] <= c
    print(f"  best cut on train: <= {best_cut:.1f}x ATR (train delta {best_delta:+.1f}R)")
    print(f"  train baseline {_fmt(_metrics(train))}")
    print(f"  train filtered {_fmt(_metrics(train, _scaled(train, predicate, 0.0)))}")
    print(f"  test  baseline {_fmt(_metrics(test))}")
    print(f"  test  filtered {_fmt(_metrics(test, _scaled(test, predicate, 0.0)))}")

    atr15 = lambda day: (days.get(day) or {}).get("ratio") is not None and days[day]["ratio"] <= 1.5
    atr_days = [day for day in eligible_days if atr15(day)]
    _report(
        "skip range <= 1.5x ATR14",
        trades,
        days,
        baseline,
        _metrics(trades, _scaled(trades, atr15, 0.0)),
        _random_control(trades, eligible_days, len(atr_days), 0.0, rng),
        len(atr_days),
        len(_scaled(trades, atr15, 0.0)),
    )
    _report(
        "half risk on range <= 1.5x ATR14",
        trades,
        days,
        baseline,
        _metrics(trades, _scaled(trades, atr15, 0.5)),
        _random_control(trades, eligible_days, len(atr_days), 0.5, rng),
        len(atr_days),
        len(_scaled(trades, atr15, 0.5)),
    )

    # Split-half consistency for the two headline rules.
    for label, rule in (
        ("bottom 30% ORB width", narrow(0.30)),
        ("range <= 1.5x ATR", atr15),
    ):
        print(f"\n## Split-half consistency ({label})")
        for half, subset in (
            (
                "2024-02..2025-05",
                [trade for trade in trades if _trade_day(trade) < date(2025, 6, 1)],
            ),
            (
                "2025-06..2026-10",
                [trade for trade in trades if _trade_day(trade) >= date(2025, 6, 1)],
            ),
        ):
            base = _metrics(subset)
            real = _metrics(subset, _scaled(subset, rule, 0.0))
            print(f"  {half}: baseline {_fmt(base)}")
            print(f"  {half}: filtered {_fmt(real)}")

    # Are the filtered trades actually worse, or are we just trading less?
    print("\n## Post-10:00 ET split (range <= 1.5x ATR)")
    post = [trade for trade in trades if _filterable(trade)]
    bad = [trade for trade in post if atr15(_trade_day(trade))]
    good = [trade for trade in post if not atr15(_trade_day(trade))]
    print(f"  narrow: {_fmt(_metrics(bad))}")
    print(f"  other : {_fmt(_metrics(good))}")
    rng_boot = random.Random(SEED)
    diffs: list[float] = []
    for _ in range(5000):
        sample_bad = [rng_boot.choice(bad)["rMultiple"] for _ in bad]
        sample_good = [rng_boot.choice(good)["rMultiple"] for _ in good]
        diffs.append(statistics.mean(sample_good) - statistics.mean(sample_bad))
    diffs.sort()
    print(
        "  mean R/trade: narrow {bad:+.3f} vs other {good:+.3f}; "
        "difference {diff:+.3f} (95% CI {low:+.3f}..{high:+.3f})".format(
            bad=statistics.mean(t["rMultiple"] for t in bad),
            good=statistics.mean(t["rMultiple"] for t in good),
            diff=statistics.mean(t["rMultiple"] for t in good) - statistics.mean(t["rMultiple"] for t in bad),
            low=diffs[int(0.025 * len(diffs))],
            high=diffs[int(0.975 * len(diffs))],
        )
    )

    # Same split for the percentile rule, to show why it does not work.
    print("\n## Post-10:00 ET split (bottom 30% by prior width)")
    pct_pred = narrow(0.30)
    bad_pct = [trade for trade in post if pct_pred(_trade_day(trade))]
    good_pct = [trade for trade in post if not pct_pred(_trade_day(trade))]
    print(f"  narrow: {_fmt(_metrics(bad_pct))}")
    print(f"  other : {_fmt(_metrics(good_pct))}")

    # Yearly and recent-period breakdown: an average over 2024-2026 can hide a
    # regime change, and the live question is the recent tape.
    print("\n## Yearly breakdown (skip range <= 1.5x ATR)")
    for year in (2024, 2025, 2026):
        subset = [trade for trade in trades if _trade_day(trade).year == year]
        if not subset:
            continue
        base = _metrics(subset)
        real = _metrics(subset, _scaled(subset, atr15, 0.0))
        print(f"  {year}: baseline {_fmt(base)}")
        print(f"  {year}: filtered {_fmt(real)}")

    print("\n## Recent windows (skip range <= 1.5x ATR)")
    for label, start in (
        ("last 12m", date(2025, 10, 1)),
        ("last 6m", date(2026, 4, 1)),
    ):
        subset = [trade for trade in trades if _trade_day(trade) >= start]
        if not subset:
            continue
        base = _metrics(subset)
        real = _metrics(subset, _scaled(subset, atr15, 0.0))
        print(f"  {label}: baseline {_fmt(base)}")
        print(f"  {label}: filtered {_fmt(real)}")
        post_subset = [trade for trade in subset if _filterable(trade)]
        bad_subset = [trade for trade in post_subset if atr15(_trade_day(trade))]
        good_subset = [trade for trade in post_subset if not atr15(_trade_day(trade))]
        print(f"  {label}: narrow post-10 {_fmt(_metrics(bad_subset))}")
        print(f"  {label}: other  post-10 {_fmt(_metrics(good_subset))}")

    # Save the headline numbers for the write-up.
    print("\n## JSON")
    print(json.dumps({
        "run": run_id,
        "baseline": baseline,
        "filterable": len(filterable),
        "eligibleDays": len(eligible_days),
    }, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
