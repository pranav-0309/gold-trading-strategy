"""Exit-shape sweep over a fixed backtest window (post-mortem §4.2 / P3-1).

The pooled corpus shows the median losing trade travels ~0.52R in favour before
reversing (51.6% reach >=0.5R, 23.3% reach >=1.0R), while TP at 2.0R is the
binding constraint. This harness runs the *same* window/dataset across a grid
of exit variants — break-even at R, a partial take-profit, ATR trailing, and
risk-reward — and prints the decision table the operator needs to pick one.

Grid axes (full by default; ``--quick`` shrinks it)::

    break_even_at_r   in {None, 0.5, 0.75, 1.0}
    partial           in {(None, None), (0.5, 1.0)}
    trailingStrip     in {False, True}
    risk_reward       in {1.0, 1.5, 2.0}

Per variant it reports trades, win-rate, net P&L, expectancy, max drawdown,
median win R, median/mean loser MFE (in R), and the fraction of losers that
reached >=0.5R / >=1.0R.

Run from ``backend/`` (MongoDB at ``mongodb://localhost:27017``, db
``gold_trading``; seed history first if needed)::

    uv run python scripts/sweep_exits.py
    uv run python scripts/sweep_exits.py --quick
    uv run python scripts/sweep_exits.py --from 2026-07-01 --to 2026-09-25
    uv run python scripts/sweep_exits.py --risk-reward 1.0,2.0 --break-even none,0.75

The script never touches MT5 and runs cache-only (no auto-backfill): it reads
the stored ``ticks_ohlc`` window directly. Each variant is one
:class:`~app.backtest.runner.BacktestRunner` run; the runner's single-flight
rule is respected by awaiting each run before starting the next.
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import asyncio
import statistics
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


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="date_from", default=None, help="Window start (ISO date).")
    parser.add_argument("--to", dest="date_to", default=None, help="Window end (ISO date).")
    parser.add_argument("--days", type=int, default=75, help="Window size in days (default 75).")
    parser.add_argument("--symbol", default=None, help="Gold symbol (default: configured).")
    parser.add_argument("--equity", type=float, default=100_000.0, help="Run base equity.")
    parser.add_argument(
        "--break-even",
        default=None,
        help="Comma list of R levels, 'none' allowed (default: full grid).",
    )
    parser.add_argument(
        "--partial",
        default=None,
        help="Comma list of 'none' or 'FRACTION:AT_R' (default: full grid).",
    )
    parser.add_argument(
        "--trailing",
        default=None,
        help="Comma list of bools, e.g. 'false,true' (default: full grid).",
    )
    parser.add_argument(
        "--risk-reward",
        dest="rr",
        default=None,
        help="Comma list of RR floats (default: 1.0,1.5,2.0).",
    )
    parser.add_argument(
        "--max-position-pct",
        type=float,
        default=1000.0,
        help="risk_overrides maxPositionPct so sizing is not notional-capped (default 1000).",
    )
    parser.add_argument("--quick", action="store_true", help="Run a reduced smoke grid.")
    return parser.parse_args()


def _floats(raw: str | None, default: list[float]) -> list[float]:
    if raw is None:
        return list(default)
    return [float(part) for part in raw.split(",") if part.strip()]


def _break_even_axis(raw: str | None, *, quick: bool) -> list[float | None]:
    if raw is not None:
        return [None if part.strip().lower() == "none" else float(part) for part in raw.split(",")]
    if quick:
        return [None, 1.0]
    return [None, 0.5, 0.75, 1.0]


def _partial_axis(raw: str | None, *, quick: bool) -> list[tuple[float | None, float | None]]:
    if raw is not None:
        out: list[tuple[float | None, float | None]] = []
        for part in raw.split(","):
            token = part.strip().lower()
            if token in ("none", ""):
                out.append((None, None))
            else:
                frac, at_r = token.split(":")
                out.append((float(frac), float(at_r)))
        return out
    base: list[tuple[float | None, float | None]] = [(None, None), (0.5, 1.0)]
    return base


def _trailing_axis(raw: str | None, *, quick: bool) -> list[bool]:
    if raw is not None:
        return [part.strip().lower() in ("1", "true", "yes") for part in raw.split(",")]
    if quick:
        return [True]
    return [False, True]


def _rr_axis(raw: str | None, *, quick: bool) -> list[float]:
    if raw is not None:
        return [float(part) for part in raw.split(",") if part.strip()]
    if quick:
        return [2.0]
    return [1.0, 1.5, 2.0]


def _default_window(days: int) -> tuple[str, str]:
    # Mirror the app default (``isoDaysAgo(75)`` .. ``isoDaysAgo(3)``): start
    # ``days`` back, end three days back so the window never leans on the
    # newest, possibly-partial bars.
    today = datetime.now(tz=UTC).date()
    return (today - timedelta(days=days)).isoformat(), (today - timedelta(days=3)).isoformat()


def _risk_usd(trade: dict[str, Any]) -> float:
    return float(trade["lots"]) * float(trade["riskInputs"]["slDistance"]) * CONTRACT_SIZE


def _summarize(label: str, run: dict[str, Any]) -> dict[str, Any]:
    stats = run["stats"] or {}
    trades: list[dict[str, Any]] = run["trades"] or []
    total = len(trades)
    wins = [t for t in trades if t["outcome"] == "win"]
    losses = [t for t in trades if t["outcome"] == "loss"]
    win_rs = sorted(t["rMultiple"] for t in wins)
    loser_mfe_r = sorted(t["mfe"] / _risk_usd(t) for t in losses if _risk_usd(t) > 0)
    reached_half = sum(1 for x in loser_mfe_r if x >= 0.5)
    reached_one = sum(1 for x in loser_mfe_r if x >= 1.0)
    net = float(stats.get("netPnl", 0.0))
    return {
        "label": label,
        "trades": total,
        "winRate": float(stats.get("winRate", 0.0)),
        "netPnl": net,
        "expectancy": net / total if total else 0.0,
        "maxDdPct": float(stats.get("maxDrawdownPct", 0.0)),
        "medianWinR": statistics.median(win_rs) if win_rs else 0.0,
        "medianLoserMfeR": statistics.median(loser_mfe_r) if loser_mfe_r else 0.0,
        "meanLoserMfeR": statistics.fmean(loser_mfe_r) if loser_mfe_r else 0.0,
        "losersReachedHalfR": reached_half / len(loser_mfe_r) if loser_mfe_r else 0.0,
        "losersReachedOneR": reached_one / len(loser_mfe_r) if loser_mfe_r else 0.0,
        "losers": len(losses),
    }


def _fmt(row: dict[str, Any]) -> str:
    return (
        f"{row['label']:<34} {row['trades']:>5} {row['winRate'] * 100:>7.1f}% "
        f"{row['netPnl']:>12,.0f} {row['expectancy']:>10,.1f} {row['maxDdPct']:>7.2f}% "
        f"{row['medianWinR']:>7.2f} {row['medianLoserMfeR']:>7.2f} {row['meanLoserMfeR']:>7.2f} "
        f"{row['losersReachedHalfR'] * 100:>8.1f}% {row['losersReachedOneR'] * 100:>8.1f}%"
    )


def _header() -> str:
    return (
        f"{'variant':<34} {'n':>5} {'win':>8} {'netPnl':>12} {'expectancy':>10} "
        f"{'maxDD':>8} {'medWinR':>7} {'medMFE':>7} {'meanMFE':>7} "
        f"{'>=0.5R':>9} {'>=1.0R':>9}"
    )


def _label(
    bg: float | None, partial: tuple[float | None, float | None], trailing: bool, rr: float
) -> str:
    be = "be=None" if bg is None else f"be={bg}R"
    frac, at_r = partial
    pt = "pt=None" if frac is None else f"pt={frac:g}@{at_r:g}R"
    return f"{be} {pt} trail={'on' if trailing else 'off'} rr={rr:g}"


async def _run_variant(
    runner: BacktestRunner,
    *,
    date_from: str,
    date_to: str,
    symbol: str,
    equity: float,
    max_position_pct: float,
    break_even_at_r: float | None,
    partial: tuple[float | None, float | None],
    trailing: bool,
    rr: float,
) -> dict[str, Any]:
    frac, at_r = partial
    sparams = StrategyParams(
        break_even_at_r=break_even_at_r,
        partial_tp_fraction=frac,
        partial_tp_at_r=at_r,
        risk_reward=rr,
    )
    params = BacktestParams(
        riskPct=1.0,
        kellyFraction=0.25,
        sessionWindows=SESSIONS,  # type: ignore[arg-type]
        biasTimeframe="H4",
        entryTimeframe="M15",
        trailingStop=trailing,
        dateFrom=date_from,
        dateTo=date_to,
        atrPeriod=14,
        autoBackfill=False,
    )
    label = _label(break_even_at_r, partial, trailing, rr)
    run_id = await runner.start(
        params,
        symbol=symbol,
        equity=equity,
        strategy_params=sparams,
        risk_overrides={"maxPositionPct": max_position_pct, "riskReward": rr},
    )
    run = await runner.wait_for(run_id, timeout_s=900.0)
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

    break_even = _break_even_axis(args.break_even, quick=args.quick)
    partials = _partial_axis(args.partial, quick=args.quick)
    trailings = _trailing_axis(args.trailing, quick=args.quick)
    rrs = _rr_axis(args.rr, quick=args.quick)

    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        ohlc = OhlcRepository(db)
        window = await ohlc.get_range(symbol, "M15", 0, 2**31, limit=1)
        if not window:
            print(f"No M15 history for {symbol}; seed with scripts/seed_recent_history.py.")
            return 1
        runner = BacktestRunner(db)

        total = len(break_even) * len(partials) * len(trailings) * len(rrs)
        print(
            f"Exit sweep · {symbol} · {date_from}..{date_to} · equity {args.equity:,.0f} · "
            f"{total} variants\n"
        )
        rows: list[dict[str, Any]] = []
        header = _header()
        print(header)
        print("-" * len(header))
        for rr in rrs:
            for trailing in trailings:
                for partial in partials:
                    for bg in break_even:
                        row = await _run_variant(
                            runner,
                            date_from=date_from,
                            date_to=date_to,
                            symbol=symbol,
                            equity=args.equity,
                            max_position_pct=args.max_position_pct,
                            break_even_at_r=bg,
                            partial=partial,
                            trailing=trailing,
                            rr=rr,
                        )
                        rows.append(row)
                        print(_fmt(row), flush=True)
        print()
        best = max(rows, key=lambda r: r["expectancy"])
        print(
            f"Best expectancy: {best['label']} "
            f"({best['expectancy']:,.1f} USD/trade, net {best['netPnl']:,.0f}, "
            f"win {best['winRate'] * 100:.1f}%, medWinR {best['medianWinR']:.2f})"
        )
        return 0
    finally:
        await close_db(client)


def main() -> int:
    return asyncio.run(main_async(_parse_args()))


if __name__ == "__main__":
    sys.exit(main())
