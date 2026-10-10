"""Detector exhaustion-filter sweep over a fixed backtest window (F6 / F8).

Post-mortem RC-1: on Sep 24 the deterministic detector shorted a V-bottom four
times because nothing encoded "the low is in". The remediation plan (F6 / F8)
adds additive, default-off ``StrategyParams`` knobs to
:mod:`app.strategy.detector`:

* ``require_new_low_bars`` / ``require_new_high_bars`` — failed-low rule
  (``no-new-extreme``).
* ``max_consecutive_higher_lows`` / ``max_consecutive_lower_highs`` —
  structure check (``structure-reversal``).
* ``min_distance_from_extreme_atr`` — distance-from-extreme
  (``too-close-to-extreme``).
* ``reject_near_level_entries`` — level gate must be a tested swing (F8).

This harness runs the *same* window/dataset across a grid of variants — the
baseline (all off), each filter alone, the roadmap 2.4 additions (``round_step``
25/50 with ``reject_near_level_entries``, the regime gate), and the combinations
— and prints the pooled decision table: trades, win-rate, net P&L, expectancy,
and the short-vs-long split. It then appends a **CV-aware** block (roadmap
2.3/2.4): per variant, from its own trade list, a purged CPCV OOS distribution
of per-trade R multiples (falling back to calendar-window means when the trade
count is too small), plus PBO (CSCV over the monthly performance matrix) and the
Deflated Sharpe Ratio. The bar is "improves OOS expectancy without killing the
short book".

Run from ``backend/`` (MongoDB at ``mongodb://localhost:27017``, db
``gold_trading``; history is already seeded)::

    uv run python scripts/sweep_detector_filters.py
    uv run python scripts/sweep_detector_filters.py --quick
    uv run python scripts/sweep_detector_filters.py --window full
    uv run python scripts/sweep_detector_filters.py --window recent
    uv run python scripts/sweep_detector_filters.py --from 2026-07-01 --to 2026-09-25

``--window full`` = 2024-02-20..2026-10-08; ``--window recent`` = the last 75
days. Cache-only (``autoBackfill=False``): it never touches MT5. Each variant is
one :class:`~app.backtest.runner.BacktestRunner` run; the single-flight rule is
respected by awaiting each run before starting the next.
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import asyncio
import statistics
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.backtest import stats as bt_stats
from app.backtest import validation as bt_validation
from app.backtest.runner import BacktestParams, BacktestRunner
from app.db.client import close_db, connect_db, get_database
from app.db.repositories import OhlcRepository
from app.settings import get_settings
from app.strategy.params import StrategyParams

GOLD_DEFAULT = "XAUUSD-VIP"
SESSIONS = ["asian", "london", "newyork", "rollover"]
CONTRACT_SIZE = 100.0

#: The fixed full window (roadmap 2.3) vs the 75-day incident window.
FULL_WINDOW = ("2024-02-20", "2026-10-08")
RECENT_DAYS = 75
#: Minimum closed trades before CPCV is meaningful: 6 groups x >=4 trades/group.
MIN_TRADES_CPCV = 24
CPCV_GROUPS = 6
CPCV_K_TEST = 2

#: The single-filter variants: label -> ``StrategyParams`` kwargs (off = omitted).
FILTERS: list[tuple[str, dict[str, Any]]] = [
    ("baseline", {}),
    (
        "failed-low/high M=12",
        {"require_new_low_bars": 12, "require_new_high_bars": 12},
    ),
    (
        "structure K=3",
        {"max_consecutive_higher_lows": 3, "max_consecutive_lower_highs": 3},
    ),
    ("distance X=1.0 ATR", {"min_distance_from_extreme_atr": 1.0}),
    ("tested levels", {"reject_near_level_entries": True}),
]

#: Roadmap 2.4 additions: the de-vacuumed level gate (round_step 25/50 with tested
#: swings), the regime gate alone, and everything together at round_step 25.
ROADMAP_24: list[tuple[str, dict[str, Any]]] = [
    ("round_step 25", {"reject_near_level_entries": True, "round_step": 25.0}),
    ("round_step 50", {"reject_near_level_entries": True, "round_step": 50.0}),
    ("regime gate", {"regime_gate_enabled": True}),
]


def _all_together() -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for _label, kwargs in FILTERS[1:]:
        merged.update(kwargs)
    return merged


def _all_plus_round25_regime() -> dict[str, Any]:
    """Everything together, de-vacuumed level gate at 25, regime gate on."""
    merged = _all_together()
    merged.update({"reject_near_level_entries": True, "round_step": 25.0})
    merged["regime_gate_enabled"] = True
    return merged


def _full_variants() -> list[tuple[str, dict[str, Any]]]:
    """Full grid: the single filters + the 2.4 additions + the two combos."""
    return [
        *FILTERS,
        *ROADMAP_24,
        ("all together", _all_together()),
        ("all + rs25 + regime", _all_plus_round25_regime()),
    ]


def _quick_variants() -> list[tuple[str, dict[str, Any]]]:
    """Reduced smoke grid: baseline, one addition of each kind, one combo."""
    return [
        FILTERS[0],
        FILTERS[3],
        ROADMAP_24[0],
        ("all + rs25 + regime", _all_plus_round25_regime()),
    ]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="date_from", default=None, help="Window start (ISO date).")
    parser.add_argument("--to", dest="date_to", default=None, help="Window end (ISO date).")
    parser.add_argument(
        "--window",
        choices=("full", "recent"),
        default="recent",
        help="full = 2024-02-20..2026-10-08; recent = last 75 days (default: recent).",
    )
    parser.add_argument("--symbol", default=None, help="Gold symbol (default: configured).")
    parser.add_argument("--equity", type=float, default=100_000.0, help="Run base equity.")
    parser.add_argument(
        "--max-position-pct",
        type=float,
        default=1000.0,
        help="risk_overrides maxPositionPct so sizing is not notional-capped (default 1000).",
    )
    parser.add_argument("--quick", action="store_true", help="Run a reduced smoke grid.")
    parser.add_argument(
        "--timeout",
        type=float,
        default=1800.0,
        help="Per-variant wall-clock budget in seconds (default 1800).",
    )
    return parser.parse_args()


def _default_window(days: int) -> tuple[str, str]:
    # Mirror sweep_exits / the app default: start ``days`` back, end three days
    # back so the window never leans on the newest, possibly-partial bars.
    today = datetime.now(tz=UTC).date()
    return (today - timedelta(days=days)).isoformat(), (today - timedelta(days=3)).isoformat()


def _side_summary(trades: list[dict[str, Any]], side: str) -> dict[str, float]:
    side_trades = [t for t in trades if t["direction"] == side]
    wins = sum(1 for t in side_trades if t["outcome"] == "win")
    pnl = sum(float(t["pnl"]) for t in side_trades)
    return {
        "n": float(len(side_trades)),
        "winRate": wins / len(side_trades) if side_trades else 0.0,
        "netPnl": pnl,
    }


def _summarize(label: str, run: dict[str, Any]) -> dict[str, Any]:
    stats = run["stats"] or {}
    trades: list[dict[str, Any]] = run["trades"] or []
    total = len(trades)
    net = float(stats.get("netPnl", 0.0))
    row: dict[str, Any] = {
        "label": label,
        "trades": total,
        "winRate": float(stats.get("winRate", 0.0)),
        "netPnl": net,
        "expectancy": net / total if total else 0.0,
    }
    for side in ("short", "long"):
        summary = _side_summary(trades, side)
        row[f"{side}N"] = summary["n"]
        row[f"{side}WinRate"] = summary["winRate"]
        row[f"{side}NetPnl"] = summary["netPnl"]
    return row


def _fmt(row: dict[str, Any]) -> str:
    return (
        f"{row['label']:<20} {row['trades']:>5} {row['winRate'] * 100:>7.1f}% "
        f"{row['netPnl']:>12,.0f} {row['expectancy']:>10,.1f} | "
        f"{row['shortN']:>4.0f} {row['shortWinRate'] * 100:>6.1f}% "
        f"{row['shortNetPnl']:>11,.0f} | "
        f"{row['longN']:>4.0f} {row['longWinRate'] * 100:>6.1f}% "
        f"{row['longNetPnl']:>11,.0f}"
    )


def _header() -> str:
    return (
        f"{'variant':<20} {'n':>5} {'win':>8} {'netPnl':>12} {'expectancy':>10} | "
        f"{'n':>4} {'short':>6} {'shortPnl':>11} | "
        f"{'n':>4} {'long':>6} {'longPnl':>11}"
    )


def _cv_header() -> str:
    return (
        f"{'':<20} {'oosMethod':>10} {'oosMean':>9} {'oosStd':>8} "
        f"{'oosP5':>9} {'PBO':>6} {'DSR':>6}"
    )


def _trade_return(trade: dict[str, Any]) -> float:
    """Per-trade return for CV: the risk-normalized R multiple.

    R is ``pnl / (lots × |entry - initialSl| × contract)``, so it is comparable
    across variants with different sizing / trade counts — the right unit for a
    CPCV OOS distribution and for the DSR across a config set.
    """
    return float(trade.get("rMultiple", 0.0) or 0.0)


def _month_key(opened_ms: int) -> str:
    return datetime.fromtimestamp(opened_ms / 1000, tz=UTC).strftime("%Y-%m")


def _monthly_means(trades: list[dict[str, Any]]) -> dict[str, float]:
    """Calendar-month mean per-trade return (UTC), keyed ``YYYY-MM``."""
    buckets: dict[str, list[float]] = {}
    for trade in trades:
        key = _month_key(int(trade["openedAt"]))
        buckets.setdefault(key, []).append(_trade_return(trade))
    return {key: statistics.fmean(vals) for key, vals in buckets.items()}


def _window_rows(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Calendar-window rows for :func:`stats.backtest_window_table` (monthly)."""
    buckets: dict[str, list[float]] = {}
    for trade in trades:
        key = _month_key(int(trade["openedAt"]))
        buckets.setdefault(key, []).append(float(trade["pnl"]))
    return [
        {
            "window": key,
            "runs": len(pnls),
            "net_pnl": pnls,
            "positive_runs": sum(1 for pnl in pnls if pnl > 0),
        }
        for key, pnls in sorted(buckets.items())
    ]


def _cpcv_fold_terminals(returns: list[float]) -> list[float] | None:
    """Per-fold OOS terminal returns via combinatorial purged CV, or None.

    Uses :func:`validation.combinatorial_purged_cv` (6 groups, 2 test → 15
    folds). Each fold's TEST trades form one OOS window; its terminal is the sum
    of the fold's per-trade returns in original order. ``label_spans=None`` is
    correct here: trades are treated as independent point labels (no spanning
    labels), so purging is the group boundary + embargo only.
    """
    n = len(returns)
    if n < MIN_TRADES_CPCV:
        return None
    folds = bt_validation.combinatorial_purged_cv(
        n,
        n_groups=CPCV_GROUPS,
        k_test=CPCV_K_TEST,
        embargo=0.01,
        label_spans=None,
    )
    terminals: list[float] = []
    for _train, test in folds:
        idx = np.asarray(test, dtype=np.int64)
        if idx.size == 0:
            continue
        sel = [returns[int(i)] for i in idx]
        terminals.append(float(statistics.fsum(sel)))
    return terminals or None


async def _run_variant(
    runner: BacktestRunner,
    *,
    label: str,
    kwargs: dict[str, Any],
    date_from: str,
    date_to: str,
    symbol: str,
    equity: float,
    max_position_pct: float,
    timeout_s: float,
) -> dict[str, Any]:
    sparams = StrategyParams(**kwargs)
    params = BacktestParams(
        riskPct=1.0,
        kellyFraction=0.25,
        sessionWindows=SESSIONS,  # type: ignore[arg-type]
        biasTimeframe="H4",
        entryTimeframe="M15",
        trailingStop=False,
        dateFrom=date_from,
        dateTo=date_to,
        atrPeriod=14,
        autoBackfill=False,
    )
    run_id = await runner.start(
        params,
        symbol=symbol,
        equity=equity,
        strategy_params=sparams,
        risk_overrides={"maxPositionPct": max_position_pct},
    )
    run = await runner.wait_for(run_id, timeout_s=timeout_s)
    if run["status"] != "complete":
        raise SystemExit(f"variant {label!r} ended {run['status']}: {run.get('error')}")
    row = _summarize(label, run)
    row["_trades"] = run["trades"] or []
    return row


def _cv_analysis(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per-variant OOS distribution + the config-set PBO/DSR block.

    Method per variant: purged CPCV OOS distribution of per-trade R multiples
    when the variant has >= ``MIN_TRADES_CPCV`` closed trades (6 groups x 2 test,
    15 folds); otherwise a calendar-window (monthly) distribution of the same
    per-trade returns, because trade N is too small for CPCV to be meaningful.
    PBO is the CSCV probability over the common monthly-mean performance matrix
    across the whole variant grid; DSR is per variant over the same grid.
    """
    analysis: dict[str, dict[str, Any]] = {}
    trial_sharpes: list[float] = []
    month_keys: set[str] = set()
    month_means: dict[str, dict[str, float]] = {}
    for row in rows:
        trades: list[dict[str, Any]] = row["_trades"]
        returns = [_trade_return(t) for t in trades]
        terminals = _cpcv_fold_terminals(returns)
        if terminals is not None and len(terminals) >= 2:
            method, values = "cpcv", terminals
        else:
            method = "window"
            monthly = _monthly_means(trades)
            values = list(monthly.values()) if len(monthly) >= 2 else returns
        mean = statistics.fmean(values) if values else 0.0
        std = statistics.stdev(values) if len(values) >= 2 else 0.0
        p5 = float(np.percentile(values, 5)) if values else 0.0
        analysis[row["label"]] = {"method": method, "mean": mean, "std": std, "p5": p5}
        trial_sharpes.append(mean / std if std > 0 else 0.0)
        mm = _monthly_means(trades)
        for key, value in mm.items():
            month_keys.add(key)
            month_means.setdefault(row["label"], {})[key] = value
    ordered_months = sorted(month_keys)
    pbo = 0.0
    if len(rows) >= 2 and len(ordered_months) >= 2:
        matrix = [
            [month_means.get(row["label"], {}).get(key, 0.0) for key in ordered_months]
            for row in rows
        ]
        pbo = bt_validation.pbo_cscv(matrix)
    for row in rows:
        trades = row["_trades"]
        returns = [_trade_return(t) for t in trades]
        dsr = bt_validation.deflated_sharpe_ratio(
            returns,
            n_trials=max(len(rows), 1),
            all_trial_sharpes=trial_sharpes,
            periods_per_year=1,
        )
        analysis[row["label"]]["pbo"] = pbo
        analysis[row["label"]]["dsr"] = dsr.dsr
    return analysis


def _cv_fmt(label: str, cv: dict[str, Any]) -> str:
    return (
        f"{label:<20} {cv['method']:>10} {cv['mean']:>9.3f} {cv['std']:>8.3f} "
        f"{cv['p5']:>9.3f} {cv['pbo']:>6.3f} {cv['dsr']:>6.3f}"
    )


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    symbol = args.symbol or settings.mt5_symbol_gold
    if args.date_from and args.date_to:
        date_from, date_to = args.date_from, args.date_to
    elif args.window == "full":
        date_from, date_to = FULL_WINDOW
    else:
        default_from, default_to = _default_window(RECENT_DAYS)
        date_from = args.date_from or default_from
        date_to = args.date_to or default_to

    variants = _quick_variants() if args.quick else _full_variants()

    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        ohlc = OhlcRepository(db)
        window = await ohlc.get_range(symbol, "M15", 0, 2**31, limit=1)
        if not window:
            print(f"No M15 history for {symbol}; seed with scripts/seed_recent_history.py.")
            return 1
        runner = BacktestRunner(db)

        print(
            f"Detector-filter sweep | {symbol} | {date_from}..{date_to} | "
            f"equity {args.equity:,.0f} | {len(variants)} variants\n"
        )
        rows: list[dict[str, Any]] = []
        header = _header()
        print(header)
        print("-" * len(header))
        for label, kwargs in variants:
            row = await _run_variant(
                runner,
                label=label,
                kwargs=kwargs,
                date_from=date_from,
                date_to=date_to,
                symbol=symbol,
                equity=args.equity,
                max_position_pct=args.max_position_pct,
                timeout_s=args.timeout,
            )
            rows.append(row)
            print(_fmt(row), flush=True)
        print()

        # CV-aware block (roadmap 2.3/2.4): per-trade OOS distribution + PBO/DSR
        # from the existing validation/stats modules. This does not change how
        # each variant was run - it only re-reads each variant's trade list.
        analysis = _cv_analysis(rows)
        cv_header = _cv_header()
        print(cv_header)
        print("-" * len(cv_header))
        for row in rows:
            print(_cv_fmt(row["label"], analysis[row["label"]]), flush=True)
        print()

        # Calendar-window table (stats.backtest_window_table) for the baseline.
        baseline = rows[0]
        window_table = bt_stats.backtest_window_table(_window_rows(baseline["_trades"]))
        print(f"Baseline monthly window table ({len(window_table)} windows):")
        print(f"{'window':<10} {'runs':>5} {'meanNetPnl':>12} {'positive':>9} {'share':>7}")
        for entry in window_table:
            print(
                f"{str(entry['window']):<10} {entry['runs']:>5} "
                f"{entry['mean_net_pnl']:>12,.1f} {entry['positive_runs']:>9} "
                f"{entry['positive_share'] * 100:>6.1f}%"
            )
        print()
        print(
            f"Baseline expectancy {baseline['expectancy']:,.1f} USD/trade "
            f"(net {baseline['netPnl']:,.0f}, {baseline['trades']} trades, "
            f"short net {baseline['shortNetPnl']:,.0f} / long net "
            f"{baseline['longNetPnl']:,.0f})"
        )
        print(
            f"OOS method: purged CPCV (6 groups x 2 test, 15 folds) when a variant "
            f"has >= {MIN_TRADES_CPCV} trades, else calendar-window (monthly) means."
        )
        return 0
    finally:
        await close_db(client)


def main() -> int:
    return asyncio.run(main_async(_parse_args()))


if __name__ == "__main__":
    sys.exit(main())
