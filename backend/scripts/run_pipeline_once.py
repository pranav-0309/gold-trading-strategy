"""On-demand Phase 4 pipeline trigger (plan §13, step 10).

Takes the latest real detector flag recomputed from stored ``ticks_ohlc``
bars and runs the full pipeline once (real TimesFM + real or stubbed LLM
depending on key availability), then prints the run id, outcome, proposed
trade, per-agent latency/cost table, and degradation flags.

Run from ``backend/``::

    uv run python scripts/run_pipeline_once.py [--equity 100000]

Sizing uses ``--equity`` (default 100k paper equity) and gold-like spec
defaults matching the broker registry; nothing is sent anywhere — the
pipeline returns a *proposed* trade only. Requires MongoDB with stored
M15/H1/H4 history (seed via ``scripts/seed_recent_history.py``).
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import asyncio
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.routes_agents import _resolve_setup, _setup_identity
from app.broker.base import SymbolSpec
from app.db.client import close_db, connect_db, get_database
from app.db.repositories import (
    ConfigRepository,
    ConfigVersionRepository,
    OhlcRepository,
    RuntimeStateRepository,
)
from app.services.config_service import ConfigService
from app.services.pipeline import run_pipeline_for_setup
from app.services.runtime_state import RuntimeStateService
from app.settings import get_settings

# Script-side spec defaults for paper sizing (mirror the broker registry's
# gold defaults; the API route resolves the live spec from the broker).
SPEC_DEFAULTS = {
    "digits": 2,
    "point": 0.01,
    "contract_size": 100.0,
    "tick_value": 1.0,
    "volume_min": 0.01,
    "volume_step": 0.01,
}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--equity",
        type=float,
        default=100_000.0,
        help="Paper equity used for engine sizing (default: 100000).",
    )
    return parser.parse_args()


def _print_step_table(summary: object) -> None:
    steps = getattr(summary, "steps", ())
    print(f"{'agent':<10} {'model':<32} {'latencyMs':>10} {'prompt':>7} {'compl':>6} {'usd':>9}")
    for step in steps:
        print(
            f"{step.agent:<10} {step.model[:32]:<32} {step.latency_ms:>10.1f} "
            f"{step.prompt_tokens:>7d} {step.completion_tokens:>6d} {step.cost_usd:>9.6f}"
        )


async def _main() -> int:
    args = _parse_args()
    settings = get_settings()
    gold = settings.mt5_symbol_gold
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        ohlc = OhlcRepository(db)
        resolved = await _resolve_setup(ohlc, gold)
        if resolved is None:
            print("NO_SETUP: stored bars hold no detector flag in the scan budget.")
            return 2
        setup, bars = resolved
        print(f"setup: {_setup_identity(setup.timeframe, setup.trigger_time_ms)}")
        print(f"  {setup.description} atr={setup.atr}")

        # Minor 12: paper sizing uses script-side spec defaults, NOT the live
        # broker registry the API route resolves — log the source so a
        # veto/trade mismatch between script and route runs is diagnosable.
        spec = SymbolSpec(symbol=gold, visible=True, **SPEC_DEFAULTS)
        print(f"spec source: script-paper-defaults {SPEC_DEFAULTS} (route uses live broker spec)")
        config = ConfigService(ConfigRepository(db), ConfigVersionRepository(db))
        runtime = RuntimeStateService(RuntimeStateRepository(db))
        summary = await run_pipeline_for_setup(
            setup,
            bars,
            reason="run-once",
            db=db,
            ohlc=ohlc,
            equity=args.equity,
            spec=spec,
            config_service=config,
            runtime=runtime,
            settings=settings,
        )
        print(f"run: {summary.run_id} outcome={summary.outcome} reason={summary.reason}")
        if summary.proposal is not None:
            print(f"proposal: {summary.proposal}")
        if summary.violation is not None:
            print(f"violation: {summary.violation}")
        print(
            f"cost: ${summary.cost_usd:.6f} latency={summary.latency_ms:.0f}ms "
            f"tokens={summary.prompt_tokens}+{summary.completion_tokens}"
        )
        print(
            f"flags: forecast_degraded={summary.forecast_degraded} "
            f"calendar_stale={summary.calendar_stale} news_degraded={summary.news_degraded}"
        )
        _print_step_table(summary)
        return 0
    finally:
        await close_db(client)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
