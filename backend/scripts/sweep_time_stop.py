"""Conditional time-stop sweep (Option C).

Base rule: at ``time_stop_bars``, if current R >= ``hold_min_r`` extend to
``extended_bars``; otherwise close. This script runs the 6-month grid from the
plan plus the ts16/no-ts controls and prints the decision table. Run from
``backend/``::

    uv run python scripts/sweep_time_stop.py
    uv run python scripts/sweep_time_stop.py --quick
    uv run python scripts/sweep_time_stop.py --from 2024-02-20 --to 2026-10-08
"""

# ruff: noqa: E402 - app imports follow the sys.path bootstrap
import argparse
import asyncio
import statistics
import sys
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.backtest.runner import BacktestParams, BacktestRunner
from app.db.client import close_db, connect_db, get_database
from app.settings import get_settings
from app.strategy.params import StrategyParams

SESSIONS = ["asian", "london", "newyork", "rollover"]
HOLDS = (0.25, 0.5, 0.75)
EXTENDED = (24, 32, 48)
CONTRACT_SIZE = 100.0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="date_from", default="2026-04-01")
    parser.add_argument("--to", dest="date_to", default="2026-10-08")
    parser.add_argument("--symbol", default=None)
    parser.add_argument("--equity", type=float, default=100_000.0)
    parser.add_argument("--risk-pct", type=float, default=0.5)
    parser.add_argument("--quick", action="store_true", help="Controls + three variants.")
    parser.add_argument(
        "--winner", action="store_true", help="Only the ts16 control + hold=0.5 ext=32."
    )
    parser.add_argument(
        "--variant", default=None, help="Run one custom hold:ext variant, e.g. 0.5:48."
    )
    return parser.parse_args()


def _variants(
    quick: bool, winner: bool = False, variant: str | None = None
) -> list[tuple[str, int | None, float | None, int | None]]:
    if variant:
        hold_raw, ext_raw = variant.split(":")
        hold, ext = float(hold_raw), int(ext_raw)
        return [(f"hold={hold:g} ext={ext}", 16, hold, ext)]
    if winner:
        return [
            ("ts16 control", 16, None, None),
            ("hold=0.5 ext=32", 16, 0.5, 32),
        ]
    variants: list[tuple[str, int | None, float | None, int | None]] = [
        ("ts16 control", 16, None, None),
        ("no time stop", None, None, None),
    ]
    grid = [
        (f"hold={hold:g} ext={ext}", 16, hold, ext)
        for ext in EXTENDED
        for hold in HOLDS
    ]
    if quick:
        grid = [
            ("hold=0.25 ext=24", 16, 0.25, 24),
            ("hold=0.5 ext=32", 16, 0.5, 32),
            ("hold=0.75 ext=48", 16, 0.75, 48),
        ]
    return [*variants, *grid]


def _stats(run: dict[str, Any]) -> dict[str, float]:
    stats = run.get("stats") or {}
    trades = run.get("trades") or []
    wins = [float(t["rMultiple"]) for t in trades if t.get("outcome") == "win"]
    losses = [float(t["rMultiple"]) for t in trades if t.get("outcome") == "loss"]
    return {
        "n": float(len(trades)),
        "win": float(stats.get("winRate", 0.0)),
        "net": float(stats.get("netPnl", 0.0)),
        "dd": float(stats.get("maxDrawdownPct", 0.0)),
        "pf": float(stats.get("profitFactor", 0.0)),
        "expectancy": (
            float(stats.get("netPnl", 0.0)) / len(trades) if trades else 0.0
        ),
        "avg_win_r": statistics.fmean(wins) if wins else 0.0,
        "avg_loss_r": statistics.fmean(losses) if losses else 0.0,
    }


async def _run_variant(
    runner: BacktestRunner,
    *,
    label: str,
    time_stop: int | None,
    hold_min_r: float | None,
    extended: int | None,
    args: argparse.Namespace,
    symbol: str,
) -> dict[str, Any]:
    sparams = StrategyParams(
        time_stop_bars=time_stop,
        time_stop_hold_min_r=hold_min_r,
        time_stop_extended_bars=extended,
    )
    params = BacktestParams(
        riskPct=args.risk_pct,
        kellyFraction=0.25,
        sessionWindows=SESSIONS,  # type: ignore[arg-type]
        biasTimeframe="H4",
        entryTimeframe="M15",
        trailingStop=False,
        dateFrom=args.date_from,
        dateTo=args.date_to,
        atrPeriod=14,
        autoBackfill=False,
    )
    run_id = await runner.start(
        params,
        symbol=symbol,
        equity=args.equity,
        strategy_params=sparams,
        risk_overrides={
            "maxPositionPct": 150.0,
            "riskPerTradePct": args.risk_pct,
            "riskReward": 2.0,
        },
    )
    run = await runner.wait_for(run_id, timeout_s=7200.0)
    if run.get("status") != "complete":
        raise SystemExit(f"{label} ended {run.get('status')}: {run.get('error')}")
    return {**_stats(run), "label": label}


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    symbol = args.symbol or settings.mt5_symbol_gold
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        runner = BacktestRunner(db)
        print(
            f"Conditional time-stop sweep · {symbol} · {args.date_from}..{args.date_to} · "
            f"risk {args.risk_pct:g}% · equity {args.equity:,.0f}\n"
        )
        header = (
            f"{'variant':<24} {'n':>5} {'win':>7} {'net':>12} {'maxDD':>7} "
            f"{'PF':>6} {'exp':>8} {'avgWinR':>8} {'avgLossR':>9}"
        )
        print(header)
        print("-" * len(header))
        rows: list[dict[str, Any]] = []
        for label, ts, hold, ext in _variants(args.quick, args.winner, args.variant):
            row = await _run_variant(
                runner,
                label=label,
                time_stop=ts,
                hold_min_r=hold,
                extended=ext,
                args=args,
                symbol=symbol,
            )
            rows.append(row)
            print(
                f"{label:<24} {row['n']:>5.0f} {row['win'] * 100:>6.1f}% "
                f"{row['net']:>12,.0f} {row['dd']:>6.2f}% {row['pf']:>6.2f} "
                f"{row['expectancy']:>8,.0f} {row['avg_win_r']:>8.2f} "
                f"{row['avg_loss_r']:>9.2f}",
                flush=True,
            )

        control = next(
            (row for row in rows if row["label"] == "ts16 control"), None
        )
        if control is None:
            print("\nCustom variant only; compare against the known ts16 control.")
            return 0
        eligible = [
            row
            for row in rows
            if row["label"] not in ("ts16 control", "no time stop")
            and row["net"] >= control["net"]
            and row["dd"] <= control["dd"] + 1.0
            and row["expectancy"] >= control["expectancy"]
        ]
        print()
        if eligible:
            best = max(eligible, key=lambda row: (row["net"], -row["dd"]))
            print(
                f"Eligible winner: {best['label']} "
                f"(net {best['net']:,.0f}, DD {best['dd']:.2f}%)"
            )
        else:
            print("No conditional variant beats the ts16 control on net/DD/expectancy.")
        return 0
    finally:
        await close_db(client)


def main() -> int:
    return asyncio.run(main_async(_parse_args()))


if __name__ == "__main__":
    sys.exit(main())
