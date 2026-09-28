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
baseline (all off), each filter alone, then all together — and prints the
decision table: trades, win-rate, net P&L, expectancy, and the short-vs-long
split. The bar is "improves pooled expectancy without killing the short book".

Run from ``backend/`` (MongoDB at ``mongodb://localhost:27017``, db
``gold_trading``; history is already seeded)::

    uv run python scripts/sweep_detector_filters.py
    uv run python scripts/sweep_detector_filters.py --quick
    uv run python scripts/sweep_detector_filters.py --from 2026-07-01 --to 2026-09-25

Cache-only (``autoBackfill=False``): it never touches MT5. Each variant is one
:class:`~app.backtest.runner.BacktestRunner` run; the single-flight rule is
respected by awaiting each run before starting the next.
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.backtest.runner import BacktestParams, BacktestRunner
from app.db.client import close_db, connect_db, get_database
from app.db.repositories import OhlcRepository
from app.settings import get_settings
from app.strategy.params import StrategyParams

GOLD_DEFAULT = "XAUUSD-VIP"
SESSIONS = ["asian", "london", "newyork", "rollover"]
CONTRACT_SIZE = 100.0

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


def _all_together() -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for _label, kwargs in FILTERS[1:]:
        merged.update(kwargs)
    return merged


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="date_from", default=None, help="Window start (ISO date).")
    parser.add_argument("--to", dest="date_to", default=None, help="Window end (ISO date).")
    parser.add_argument("--days", type=int, default=75, help="Window size in days (default 75).")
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
    return _summarize(label, run)


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    symbol = args.symbol or settings.mt5_symbol_gold
    if args.date_from and args.date_to:
        date_from, date_to = args.date_from, args.date_to
    else:
        default_from, default_to = _default_window(args.days)
        date_from = args.date_from or default_from
        date_to = args.date_to or default_to

    variants = list(FILTERS)
    if not args.quick:
        variants.append(("all together", _all_together()))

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
        baseline = rows[0]
        print(
            f"Baseline expectancy {baseline['expectancy']:,.1f} USD/trade "
            f"(net {baseline['netPnl']:,.0f}, {baseline['trades']} trades, "
            f"short net {baseline['shortNetPnl']:,.0f} / long net "
            f"{baseline['longNetPnl']:,.0f})"
        )
        return 0
    finally:
        await close_db(client)


def main() -> int:
    return asyncio.run(main_async(_parse_args()))


if __name__ == "__main__":
    sys.exit(main())
