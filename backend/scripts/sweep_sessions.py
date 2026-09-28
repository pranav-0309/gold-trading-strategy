"""Long-book / session / hour sweep over a fixed backtest window (P3-3).

Post-mortem §4.4: the 64-run corpus shows longs structurally unprofitable in
this regime (WR 0.31, −$4,968 pooled vs shorts WR 0.47, +$18,856), the asian
session the worst cell (WR 0.33, −$2,074), and a handful of UTC hours sharply
negative (22:00 WR 0.11, 07:00 WR 0.18, 02:00–04:00, 13:00, 18:00). This
harness reruns the *same* window across the candidate policies and prints the
decision table — including the long/short split the plan asks for — so the
operator can pick one honestly.

Variants (full by default; ``--quick`` trims the hour blocks)::

    baseline                 all sessions, longs allowed, no hour block
    no_longs                 ``allow_longs=False``
    block_h22 / h7 / h234 / h13 / h18
    block_h_all              {02,03,04,07,13,18,22}
    london_ny_only           sessionWindows = [london, newyork]
    asian_rsi_asym           asian short zone tightened to [30, 50]

Per variant it reports trades, win-rate, net P&L, expectancy, max drawdown,
and the long vs short split (n, WR, net P&L each).

Run from ``backend/`` (MongoDB at ``mongodb://localhost:27017``, db
``gold_trading``; seed history first if needed)::

    uv run python scripts/sweep_sessions.py
    uv run python scripts/sweep_sessions.py --quick
    uv run python scripts/sweep_sessions.py --from 2026-07-01 --to 2026-09-25
    uv run python scripts/sweep_sessions.py --days 150

The script never touches MT5 and runs cache-only (no auto-backfill): it reads
the stored ``ticks_ohlc`` window directly. Each variant is one
:class:`~app.backtest.runner.BacktestRunner` run; the runner's single-flight
rule is respected by awaiting each run before starting the next.

Honest scope note: ``blocked_hours_utc`` is enforced by the **backtest** entry
gate only (``app/backtest/bt_strategy.py``). Live parity keeps
``StrategyParams()`` defaults, and ``app/live/*`` is not wired for the hour
block — promoting it is a separate, explicit decision.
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
from app.strategy.params import SessionRsiBand, StrategyParams

GOLD_DEFAULT = "XAUUSD-VIP"
SESSIONS = ["asian", "london", "newyork", "rollover"]
CONTRACT_SIZE = 100.0

#: Hour-block variants keyed by label → blocked UTC hours.
HOUR_BLOCKS: dict[str, tuple[int, ...]] = {
    "block_h22": (22,),
    "block_h7": (7,),
    "block_h234": (2, 3, 4),
    "block_h13": (13,),
    "block_h18": (18,),
    "block_h_all": (2, 3, 4, 7, 13, 18, 22),
}

#: ``--quick`` runs only the union block, not each single hour.
QUICK_HOUR_BLOCKS = {"block_h_all"}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="date_from", default=None, help="Window start (ISO date).")
    parser.add_argument("--to", dest="date_to", default=None, help="Window end (ISO date).")
    parser.add_argument("--days", type=int, default=150, help="Window size in days (default 150).")
    parser.add_argument("--symbol", default=None, help="Gold symbol (default: configured).")
    parser.add_argument("--equity", type=float, default=100_000.0, help="Run base equity.")
    parser.add_argument("--quick", action="store_true", help="Run a reduced smoke grid.")
    return parser.parse_args()


def _default_window(days: int) -> tuple[str, str]:
    # Start ``days`` back, end three days back so the window never leans on the
    # newest, possibly-partial bars (mirrors ``sweep_exits.py``).
    today = datetime.now(tz=UTC).date()
    return (today - timedelta(days=days)).isoformat(), (today - timedelta(days=3)).isoformat()


def _split(prefix: str, trades: list[dict[str, Any]]) -> dict[str, Any]:
    """Long/short split summary for one variant's trades."""
    longs = [t for t in trades if t["direction"] == "long"]
    shorts = [t for t in trades if t["direction"] == "short"]

    def _book(rows: list[dict[str, Any]]) -> tuple[int, float, float]:
        if not rows:
            return 0, 0.0, 0.0
        wins = sum(1 for t in rows if t["outcome"] == "win")
        net = sum(float(t["pnl"]) for t in rows)
        return len(rows), wins / len(rows), net

    ln, lwr, lp = _book(longs)
    sn, swr, sp = _book(shorts)
    return {
        f"{prefix}LongN": ln,
        f"{prefix}LongWr": lwr,
        f"{prefix}LongNet": lp,
        f"{prefix}ShortN": sn,
        f"{prefix}ShortWr": swr,
        f"{prefix}ShortNet": sp,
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
        "maxDdPct": float(stats.get("maxDrawdownPct", 0.0)),
    }
    row.update(_split("", trades))
    return row


def _fmt(row: dict[str, Any]) -> str:
    return (
        f"{row['label']:<18} {row['trades']:>5} {row['winRate'] * 100:>6.1f}% "
        f"{row['netPnl']:>11,.0f} {row['expectancy']:>9,.1f} {row['maxDdPct']:>7.2f}% "
        f"| L {row['LongN']:>4} {row['LongWr'] * 100:>5.1f}% {row['LongNet']:>10,.0f} "
        f"| S {row['ShortN']:>4} {row['ShortWr'] * 100:>5.1f}% {row['ShortNet']:>10,.0f}"
    )


def _header() -> str:
    return (
        f"{'variant':<18} {'n':>5} {'win':>7} {'netPnl':>11} {'expect/tr':>9} {'maxDD':>8} "
        f"| {'long n':>7} {'WR':>6} {'net':>10} "
        f"| {'short n':>8} {'WR':>6} {'net':>10}"
    )


async def _run_variant(
    runner: BacktestRunner,
    *,
    date_from: str,
    date_to: str,
    symbol: str,
    equity: float,
    sessions: list[str],
    sparams: StrategyParams,
) -> dict[str, Any]:
    params = BacktestParams(
        riskPct=1.0,
        kellyFraction=0.25,
        sessionWindows=sessions,  # type: ignore[arg-type]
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
        risk_overrides={"maxPositionPct": 1000.0},
    )
    run = await runner.wait_for(run_id, timeout_s=1800.0)
    if run["status"] != "complete":
        raise SystemExit(f"variant ended {run['status']}: {run.get('error')}")
    return run


def _variants(quick: bool) -> list[tuple[str, list[str], StrategyParams]]:
    """The (label, sessionWindows, strategy_params) grid."""
    out: list[tuple[str, list[str], StrategyParams]] = [
        ("baseline", SESSIONS, StrategyParams()),
        ("no_longs", SESSIONS, StrategyParams(allow_longs=False)),
    ]
    for label, hours in HOUR_BLOCKS.items():
        if quick and label not in QUICK_HOUR_BLOCKS:
            continue
        out.append((label, SESSIONS, StrategyParams(blocked_hours_utc=hours)))
    out.append(("london_ny_only", ["london", "newyork"], StrategyParams()))
    out.append(
        (
            "asian_rsi_asym",
            SESSIONS,
            StrategyParams(session_rsi_bands=(SessionRsiBand("asian", "short", 30.0, 50.0),)),
        )
    )
    return out


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    symbol = args.symbol or settings.mt5_symbol_gold
    if args.date_from and args.date_to:
        date_from, date_to = args.date_from, args.date_to
    else:
        default_from, default_to = _default_window(args.days)
        date_from = args.date_from or default_from
        date_to = args.date_to or default_to

    variants = _variants(args.quick)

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
            f"Session/long sweep · {symbol} · {date_from}..{date_to} · equity "
            f"{args.equity:,.0f} · {len(variants)} variants\n"
        )
        rows: list[dict[str, Any]] = []
        header = _header()
        print(header)
        print("-" * len(header))
        for label, sessions, sparams in variants:
            run = await _run_variant(
                runner,
                date_from=date_from,
                date_to=date_to,
                symbol=symbol,
                equity=args.equity,
                sessions=sessions,
                sparams=sparams,
            )
            row = _summarize(label, run)
            rows.append(row)
            print(_fmt(row), flush=True)
        print()
        best = max(rows, key=lambda r: r["expectancy"])
        baseline = next(r for r in rows if r["label"] == "baseline")
        print(
            f"Best expectancy: {best['label']} "
            f"({best['expectancy']:,.1f} USD/trade, net {best['netPnl']:,.0f}, "
            f"win {best['winRate'] * 100:.1f}%)"
        )
        print(
            f"Baseline: net {baseline['netPnl']:,.0f}, win {baseline['winRate'] * 100:.1f}%, "
            f"long net {baseline['LongNet']:,.0f} ({baseline['LongN']} trades), "
            f"short net {baseline['ShortNet']:,.0f} ({baseline['ShortN']} trades)"
        )
        return 0
    finally:
        await close_db(client)


def main() -> int:
    return asyncio.run(main_async(_parse_args()))


if __name__ == "__main__":
    sys.exit(main())
