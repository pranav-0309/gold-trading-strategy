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

import numpy as np

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.backtest import validation as bt_validation
from app.backtest.runner import BacktestParams, BacktestRunner
from app.db.client import close_db, connect_db, get_database
from app.db.repositories import OhlcRepository
from app.settings import get_settings
from app.strategy.params import StrategyParams

GOLD_DEFAULT = "XAUUSD-VIP"
SESSIONS = ["asian", "london", "newyork", "rollover"]
CONTRACT_SIZE = 100.0
#: Minimum closed trades before CPCV is meaningful (mirrors the detector sweep).
MIN_TRADES_CPCV = 24
CPCV_GROUPS = 6
CPCV_K_TEST = 2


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
        "--time-stop",
        dest="time_stop",
        default=None,
        help="Comma list of bar counts, 'none' allowed (default: none,16).",
    )
    parser.add_argument(
        "--max-position-pct",
        type=float,
        default=1000.0,
        help="risk_overrides maxPositionPct so sizing is not notional-capped (default 1000).",
    )
    parser.add_argument(
        "--design",
        choices=("ofat", "full"),
        default="ofat",
        help=(
            "ofat (default) = baseline + one axis at a time + one full combo "
            "(~9 variants, full history feasible); pass an explicit axis "
            "(--break-even/--partial/--trailing/--rr/--time-stop) to run the "
            "full cross-product of the axes you name (days of compute)."
        ),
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


def _time_stop_axis(raw: str | None, *, quick: bool) -> list[int | None]:
    if raw is not None:
        return [None if part.strip().lower() == "none" else int(part) for part in raw.split(",")]
    if quick:
        return [None]
    return [None, 16]


ExitVariant = tuple[float | None, tuple[float | None, float | None], bool, float, int | None]
#: The roadmap 3.1 baseline: no exit levers, the current behaviour.
BASELINE_EXIT: ExitVariant = (None, (None, None), False, 2.0, None)


def _ofat_variants() -> list[ExitVariant]:
    """Baseline + one axis at a time + one full combo (roadmap 3.1, feasible).

    A full factorial is ~36h of single-flight backtests on the real window, so
    the default design isolates each exit lever against the baseline first,
    then runs the roadmap's recommended combination once. Selection is by the
    CPCV OOS distribution (see :func:`_cv_analysis`), not peak PnL.
    """
    variants: list[ExitVariant] = [BASELINE_EXIT]
    # Break-even: the roadmap grid {0.5, 1.0}.
    for bg in (0.5, 1.0):
        variants.append((bg, (None, None), False, 2.0, None))
    # Partial TP: bank half at 1R.
    variants.append((None, (0.5, 1.0), False, 2.0, None))
    # Risk-reward: {1.0, 1.5}.
    for rr in (1.0, 1.5):
        variants.append((None, (None, None), False, rr, None))
    # Trailing stop on.
    variants.append((None, (None, None), True, 2.0, None))
    # Time stop.
    variants.append((None, (None, None), False, 2.0, 16))
    # The roadmap's recommended combination (BE 1R + partial 0.5@1R + RR 2 + time stop).
    variants.append((1.0, (0.5, 1.0), False, 2.0, 16))
    return variants


def _full_variants(
    break_even: list[float | None],
    partials: list[tuple[float | None, float | None]],
    trailings: list[bool],
    rrs: list[float],
    time_stops: list[int | None],
) -> list[ExitVariant]:
    return [
        (bg, partial, trailing, rr, ts)
        for ts in time_stops
        for rr in rrs
        for trailing in trailings
        for partial in partials
        for bg in break_even
    ]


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
    bg: float | None,
    partial: tuple[float | None, float | None],
    trailing: bool,
    rr: float,
    time_stop: int | None = None,
) -> str:
    be = "be=None" if bg is None else f"be={bg}R"
    frac, at_r = partial
    pt = "pt=None" if frac is None else f"pt={frac:g}@{at_r:g}R"
    ts = "" if time_stop is None else f" ts={time_stop}"
    return f"{be} {pt} trail={'on' if trailing else 'off'} rr={rr:g}{ts}"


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
    time_stop: int | None = None,
) -> dict[str, Any]:
    frac, at_r = partial
    sparams = StrategyParams(
        break_even_at_r=break_even_at_r,
        partial_tp_fraction=frac,
        partial_tp_at_r=at_r,
        risk_reward=rr,
        time_stop_bars=time_stop,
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
    label = _label(break_even_at_r, partial, trailing, rr, time_stop)
    run_id = await runner.start(
        params,
        symbol=symbol,
        equity=equity,
        strategy_params=sparams,
        risk_overrides={"maxPositionPct": max_position_pct, "riskReward": rr},
    )
    run = await runner.wait_for(run_id, timeout_s=5400.0)
    if run["status"] != "complete":
        raise SystemExit(f"variant {label!r} ended {run['status']}: {run.get('error')}")
    row = _summarize(label, run)
    row["_trades"] = run.get("trades") or []
    return row


def _cpcv_terminals(returns: list[float]) -> list[float] | None:
    """Per-fold OOS terminal R sums (CPCV 6x2) or None when N is too small."""
    n = len(returns)
    if n < MIN_TRADES_CPCV:
        return None
    folds = bt_validation.combinatorial_purged_cv(
        n, n_groups=CPCV_GROUPS, k_test=CPCV_K_TEST, embargo=0.01, label_spans=None
    )
    terminals: list[float] = []
    for _train, test in folds:
        idx = np.asarray(test, dtype=np.int64)
        if idx.size == 0:
            continue
        terminals.append(float(sum(returns[int(i)] for i in idx)))
    return terminals or None


def _cv_analysis(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per-variant OOS R distribution + config-set PBO/DSR (roadmap 3.1).

    Selection is by the OOS distribution (mean / 5th percentile), NOT peak PnL:
    per-trade R is the risk-normalized unit, so variants with different sizing
    and trade counts are comparable.
    """
    analysis: dict[str, dict[str, Any]] = {}
    trial_sharpes: list[float] = []
    month_keys: set[str] = set()
    month_means: dict[str, dict[str, float]] = {}

    def _month_key(opened_ms: int) -> str:
        return datetime.fromtimestamp(opened_ms / 1000, tz=UTC).strftime("%Y-%m")

    def _monthly_means(trades: list[dict[str, Any]]) -> dict[str, float]:
        buckets: dict[str, list[float]] = {}
        for t in trades:
            buckets.setdefault(_month_key(int(t["openedAt"])), []).append(float(t["rMultiple"]))
        return {k: statistics.fmean(v) for k, v in buckets.items()}

    for row in rows:
        trades = row["_trades"]
        returns = [float(t.get("rMultiple", 0.0) or 0.0) for t in trades]
        terminals = _cpcv_terminals(returns)
        if terminals is not None and len(terminals) >= 2:
            method, values = "cpcv", terminals
        else:
            method = "window"
            monthly = _monthly_means(trades)
            values = list(monthly.values()) if len(monthly) >= 2 else returns
        mean = statistics.fmean(values) if values else 0.0
        std = statistics.stdev(values) if len(values) >= 2 else 0.0
        p5 = float(np.percentile(values, 5)) if values else 0.0
        analysis[row["label"]] = {
            "method": method,
            "mean": mean,
            "std": std,
            "p5": p5,
            "n": len(returns),
        }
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
        returns = [float(t.get("rMultiple", 0.0) or 0.0) for t in row["_trades"]]
        dsr = bt_validation.deflated_sharpe_ratio(
            returns,
            n_trials=max(len(rows), 1),
            all_trial_sharpes=trial_sharpes,
            periods_per_year=1,
        )
        analysis[row["label"]]["pbo"] = pbo
        analysis[row["label"]]["dsr"] = dsr.dsr
    return analysis


def _cv_header() -> str:
    return (
        f"{'variant':<34} {'method':>8} {'oosMean':>9} {'oosStd':>8} "
        f"{'oosP5':>9} {'PBO':>6} {'DSR':>6}"
    )


def _cv_fmt(label: str, cv: dict[str, Any]) -> str:
    return (
        f"{label:<34} {cv['method']:>8} {cv['mean']:>9.3f} {cv['std']:>8.3f} "
        f"{cv['p5']:>9.3f} {cv['pbo']:>6.3f} {cv['dsr']:>6.3f}"
    )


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
    time_stops = _time_stop_axis(args.time_stop, quick=args.quick)
    if args.design == "ofat" and all(
        getattr(args, name) is None
        for name in ("break_even", "partial", "trailing", "rr", "time_stop")
    ):
        variants = _ofat_variants()
    else:
        variants = _full_variants(break_even, partials, trailings, rrs, time_stops)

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
            f"Exit sweep · {symbol} · {date_from}..{date_to} · equity {args.equity:,.0f} · "
            f"{len(variants)} variants ({args.design})\n"
        )
        rows: list[dict[str, Any]] = []
        header = _header()
        print(header)
        print("-" * len(header))
        for bg, partial, trailing, rr, ts in variants:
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
                time_stop=ts,
            )
            rows.append(row)
            print(_fmt(row), flush=True)
        print()

        # CV-aware block (roadmap 3.1): OOS distribution + PBO/DSR from the
        # per-trade R multiples. Selection is by OOS, never by peak PnL.
        analysis = _cv_analysis(rows)
        cv_header = _cv_header()
        print(cv_header)
        print("-" * len(cv_header))
        for row in rows:
            print(_cv_fmt(row["label"], analysis[row["label"]]), flush=True)
        print()
        # Best by OOS mean R (the distribution's centre), tie-broken by OOS P5.
        best = max(rows, key=lambda r: (analysis[r["label"]]["mean"], analysis[r["label"]]["p5"]))
        bcv = analysis[best["label"]]
        print(
            f"Best OOS mean R: {best['label']} "
            f"(oosMean {bcv['mean']:.3f}R, oosP5 {bcv['p5']:.3f}R, DSR {bcv['dsr']:.3f}, "
            f"PBO {bcv['pbo']:.3f}; peak-expectancy {best['expectancy']:,.1f} USD/trade, "
            f"net {best['netPnl']:,.0f})"
        )
        return 0
    finally:
        await close_db(client)


def main() -> int:
    return asyncio.run(main_async(_parse_args()))


if __name__ == "__main__":
    sys.exit(main())
