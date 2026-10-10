"""Monte-Carlo resampling of closed-trade R-multiples -> max-drawdown risk.

Roadmap 5.5 / target-architecture §3.3: bootstrap the strategy's per-trade
R-multiples at a proposed risk fraction and report the drawdown distribution.
The decision rule (documented exit criterion):

    **Accept the size when P95 max drawdown < 30% and ruin (equity <= 0) < 1%.**

Method: draw ``--iters`` (default 10000) bootstrap sequences of length
``--length`` (default = the observed trade count) with replacement from the
empirical R-multiple pool, apply a compounding equity model at ``--risk-pct``
(default 1.0% of *current* equity per trade: ``equity *= 1 + risk_pct/100 * R``),
and take the max peak-to-trough drawdown of each path. Prints P50/P95/P99 maxDD
and the ruin probability.

Input (pick one):

* ``--trades-json PATH`` — a JSON list of numbers (R-multiples), or a list of
  objects carrying a ``rMultiple`` key (e.g. a saved ``trades`` array).
* ``--from-run RUN_ID`` — pull that complete backtest run's trades from Mongo.
* neither — the latest ``status="complete"`` run's trades from Mongo.

Mongo access lives ONLY in this script (like ``scripts/sweep_exits.py``); the
simulation itself is pure numpy/math. Run from ``backend/``::

    uv run python scripts/mc_risk.py --from-run <run_id> --risk-pct 1.0
    uv run python scripts/mc_risk.py --trades-json trades.json --risk-pct 0.5
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.client import close_db, connect_db, get_database
from app.settings import get_settings

#: Documented exit criterion (target-architecture §3.3).
MAX_P95_DRAWDOWN_PCT = 30.0
MAX_RUIN_PROBABILITY = 0.01


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-run", dest="from_run", default=None, help="Backtest run id.")
    parser.add_argument(
        "--trades-json",
        dest="trades_json",
        default=None,
        help="Path to a JSON list of R-multiples (or objects with 'rMultiple').",
    )
    parser.add_argument("--risk-pct", type=float, default=1.0, help="Risk %% of equity/trade.")
    parser.add_argument("--iters", type=int, default=10_000, help="Monte-Carlo paths.")
    parser.add_argument(
        "--length",
        type=int,
        default=None,
        help="Trades per path (default: the observed trade count).",
    )
    parser.add_argument("--seed", type=int, default=12345, help="RNG seed (reproducibility).")
    return parser.parse_args()


def _r_multiples_from_objects(trades: list[Any]) -> list[float]:
    """Extract R-multiples from a backtest ``trades`` array (objects).

    Non-finite values (NaN/inf) are dropped: a single NaN would silently poison
    every ``np.percentile`` and the drawdown stats.
    """
    out: list[float] = []
    for trade in trades:
        raw = trade.get("rMultiple", 0.0) if isinstance(trade, dict) else trade
        value = float(raw or 0.0)
        if math.isfinite(value):
            out.append(value)
    return out


def _load_trades_json(path: str) -> list[float]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError("--trades-json must contain a JSON list")
    return _r_multiples_from_objects(payload)


async def _load_trades_from_mongo(run_id: str | None) -> list[float]:
    settings = get_settings()
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        if run_id is not None:
            doc = await db["backtest_runs"].find_one({"_id": run_id})
        else:
            doc = await db["backtest_runs"].find_one(
                {"status": "complete"}, sort=[("startedAt", -1)]
            )
        if not doc:
            where = f"run {run_id!r}" if run_id else "a complete run"
            raise ValueError(f"no backtest run found for {where}")
        trades = doc.get("trades") or []
        if not trades:
            raise ValueError(f"run {doc.get('_id')!r} has no closed trades to resample")
        print(f"source: backtest_runs {doc.get('_id')!r} ({len(trades)} trades)")
        return _r_multiples_from_objects(trades)
    finally:
        await close_db(client)


def _max_drawdown_pct(equity_path: np.ndarray) -> np.ndarray:
    """Per-path peak-to-trough drawdown as a %, from a (paths, steps) matrix."""
    peaks = np.maximum.accumulate(equity_path, axis=1)
    drawdowns = (peaks - equity_path) / np.where(peaks > 0, peaks, 1.0) * 100.0
    return drawdowns.max(axis=1)


def simulate(
    r_multiples: list[float],
    *,
    risk_pct: float,
    iters: int,
    length: int | None = None,
    seed: int = 12345,
    start_equity: float = 100_000.0,
) -> dict[str, float]:
    """Bootstrap the R-multiple pool and return drawdown/ruin statistics.

    Pure numpy. Compounding model: per trade ``equity *= 1 + (risk_pct/100) * R``
    (``R`` the sampled multiple). Returns ``p50``/``p95``/``p99`` max drawdown %,
    ``mean``, ``ruin`` probability (equity <= 0 at any point) and the sample size
    actually used.
    """
    if not r_multiples:
        raise ValueError("r_multiples must be non-empty")
    if iters < 1:
        raise ValueError("iters must be >= 1")
    rng = np.random.default_rng(seed)
    pool = np.asarray(r_multiples, dtype=np.float64)
    step_count = length if length is not None else len(pool)
    if step_count < 1:
        raise ValueError("length must be >= 1")
    samples = rng.choice(pool, size=(iters, step_count), replace=True)
    returns = 1.0 + (risk_pct / 100.0) * samples
    equity = start_equity * np.cumprod(returns, axis=1)
    equity = np.concatenate([np.full((iters, 1), start_equity), equity], axis=1)
    max_dd = _max_drawdown_pct(equity)
    ruined = equity.min(axis=1) <= 0.0
    return {
        "p50": float(np.percentile(max_dd, 50)),
        "p95": float(np.percentile(max_dd, 95)),
        "p99": float(np.percentile(max_dd, 99)),
        "mean": float(max_dd.mean()),
        "ruin": float(ruined.mean()),
        "trades_per_path": float(step_count),
        "iters": float(iters),
    }


def _main_sync(args: argparse.Namespace) -> int:
    if args.trades_json is not None:
        r_multiples = _load_trades_json(args.trades_json)
    else:
        r_multiples = asyncio.run(_load_trades_from_mongo(args.from_run))
    stats = simulate(
        r_multiples,
        risk_pct=args.risk_pct,
        iters=args.iters,
        length=args.length,
        seed=args.seed,
    )
    print(f"R-multiples: {len(r_multiples)}")
    if len(r_multiples) == 1:
        print("WARNING: a single R-multiple has no dispersion; drawdowns are deterministic.")
    print(f"risk/trade: {args.risk_pct}%  ·  paths: {args.iters:.0f}  ·  seed: {args.seed}")
    print(f"mean maxDD: {stats['mean']:.2f}%")
    print(f"P50 maxDD: {stats['p50']:.2f}%")
    print(f"P95 maxDD: {stats['p95']:.2f}%")
    print(f"P99 maxDD: {stats['p99']:.2f}%")
    print(f"ruin (equity <= 0): {stats['ruin'] * 100:.3f}%")
    print(
        "  note: with R-multiples ruin requires a single R < -100/risk_pct "
        "(e.g. -100R at 1%); realistic pools never contain it, so this is "
        "normally 0 and the verdict rests on P95 maxDD."
    )
    ok = stats["p95"] < MAX_P95_DRAWDOWN_PCT and stats["ruin"] < MAX_RUIN_PROBABILITY
    print(
        f"\nexit criterion: P95 maxDD < {MAX_P95_DRAWDOWN_PCT:.0f}% "
        f"and ruin < {MAX_RUIN_PROBABILITY * 100:.0f}%  ->  "
        f"{'PASS' if ok else 'FAIL'}"
    )
    return 0 if ok else 1


def main() -> int:
    args = _parse_args()
    if args.risk_pct < 0.0:
        print("--risk-pct must be >= 0", file=sys.stderr)
        return 2
    if args.risk_pct > 5.0:
        print(
            f"WARNING: {args.risk_pct}% per trade is far above the sane range "
            "(the target-architecture doc calls >5% ruinous).",
            file=sys.stderr,
        )
    if not math.isfinite(args.risk_pct):
        print("--risk-pct must be finite", file=sys.stderr)
        return 2
    return _main_sync(args)


if __name__ == "__main__":
    sys.exit(main())
