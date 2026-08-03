"""CLI entry: `python -m mrg.cli.run_backtest --config <yaml> [--rolling] [--json]`.

Loads YAML, calls run_segmented() (or run_rolling_oos() with --rolling),
persists each result, renders charts to reports/backtest_<id>/, and prints
a summary to stdout.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from mrg import db as db_module
from mrg.strategy.backtest import (
    BacktestConfig,
    persist_run,
    run_rolling_oos,
    run_segmented,
)
from mrg.strategy.engine import Candle as EngineCandle
from mrg.strategy.reports import render_charts


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--rolling", action="store_true")
    parser.add_argument("--db-path", type=Path, default=None)
    parser.add_argument("--reports-dir", type=Path, default=Path("./reports"))
    args = parser.parse_args()

    config = BacktestConfig.from_yaml(args.config.read_text())

    db = db_module.SessionLocal()
    try:
        from mrg.models import Candle
        rows = db.query(Candle).filter(
            Candle.instrument == "XAU_USD", Candle.granularity == "H4"
        ).order_by(Candle.timestamp.asc()).all()
        candles = [
            EngineCandle(
                timestamp=datetime.fromisoformat(r.timestamp.replace("Z", "+00:00")),
                open=r.open, high=r.high, low=r.low, close=r.close, volume=r.volume,
            )
            for r in rows
        ]
    finally:
        db.close()

    if not candles:
        print("No XAU/USD H4 candles in the DB. Run backfill first:", file=sys.stderr)
        print("  python -m mrg.data.backfill", file=sys.stderr)
        return 1

    if args.rolling:
        results = run_rolling_oos(config, candles, daily_indicators=[], events=[])
    else:
        results = run_segmented(config, candles, daily_indicators=[], events=[])

    args.reports_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, dict] = {}

    for name, result in (results.items() if isinstance(results, dict) else
                         [(str(i), r) for i, r in enumerate(results)]):
        seg_id = f"{result.run_id}_{name}"
        result.run_id = seg_id
        db = db_module.SessionLocal()
        try:
            persist_run(seg_id, result, db)
        finally:
            db.close()
        out_dir = args.reports_dir / f"backtest_{seg_id}"
        render_charts(
            out_dir=out_dir,
            equity_curve=result.equity_curve,
            drawdown_curve=result.drawdown_curve,
            monthly_returns_=result.monthly_returns,
            regime_coverage=result.regime_coverage,
            by_regime_metrics=result.by_regime_metrics,
            run_id=seg_id,
        )
        summary[name] = result.metrics

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        for name, metrics in summary.items():
            print(f"=== {name} ===")
            for k, v in metrics.items():
                if isinstance(v, float):
                    print(f"  {k}: {v:.4f}")
                else:
                    print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
