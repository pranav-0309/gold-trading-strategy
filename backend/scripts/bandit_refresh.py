"""Monthly Phase-7 bandit refresh: reweight the strategy primaries.

Roadmap Phase 7: a non-stationary (sliding-window / discounted) Thompson bandit
reallocates WEIGHT among the fixed primaries (trend / range-fade / event-fade)
from their recent realised outcomes. It never tunes parameters, direction, entry,
or exit -- only whole primaries get re-weighted.

This script is the monthly driver. It:

1. loads the persisted ``primary_weights`` singleton (inert/empty when absent),
2. optionally applies a batch of labelled outcomes (``--outcomes-json``),
3. recomputes the allocation with a seeded rng (reproducible),
4. persists the refreshed snapshot (unless ``--dry-run``),
5. prints the outcome counts, the allocation shares and the sizing multipliers.

``--mode`` mirrors ``RiskConfig.primaryWeightMode``: ``off`` keeps the service
inert (every multiplier is 1.0). The bandit only matters once more than one
primary is actually traded; until then this job is a no-op by construction.

The labelling of live/backtest trades into ``(primary, won)`` outcomes is the
remaining wiring (a trade's primary is its causal regime at entry); this script
takes already-labelled outcomes so it can also be driven from a saved file.

Mongo access lives ONLY here (like ``scripts/sweep_exits.py`` / ``mc_risk.py``).
Run from ``backend/``::

    uv run python scripts/bandit_refresh.py --dry-run
    uv run python scripts/bandit_refresh.py --outcomes-json outcomes.json --seed 7
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.bandit.primary import Primary
from app.bandit.service import BanditService
from app.db.client import close_db, connect_db, get_database
from app.db.repositories import PrimaryWeightsRepository
from app.settings import get_settings

#: primary value -> enum member, for parsing the outcomes file.
_PRIMARY_BY_VALUE: dict[str, Primary] = {primary.value: primary for primary in Primary}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--outcomes-json",
        dest="outcomes_json",
        default=None,
        help="JSON list of labelled outcomes: "
        "{'primary': <trend|range_fade|event_fade>, 'won': bool}.",
    )
    parser.add_argument(
        "--mode",
        default="off",
        choices=("off", "size"),
        help="Weighting mode (mirrors RiskConfig.primaryWeightMode).",
    )
    parser.add_argument("--seed", type=int, default=12345, help="RNG seed (reproducibility).")
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="Compute and print but do NOT persist the refreshed snapshot.",
    )
    return parser.parse_args()


def _load_outcomes(path: str) -> list[tuple[Primary, bool]]:
    """Parse a JSON list of labelled outcomes into ``(Primary, won)`` pairs.

    Accepts objects ``{"primary": <value>, "won": <bool>}`` or 2-item arrays
    ``[<value>, <bool>]``. An unknown primary value is a hard error (a typo must
    not silently vanish), as is a malformed entry.
    """
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError("--outcomes-json must contain a JSON list")
    out: list[tuple[Primary, bool]] = []
    for index, entry in enumerate(payload):
        if isinstance(entry, dict):
            raw_primary = entry.get("primary")
            raw_won = entry.get("won")
        elif isinstance(entry, (list, tuple)) and len(entry) == 2:
            raw_primary, raw_won = entry
        else:
            raise ValueError(f"outcome #{index} must be an object or 2-item array, got {entry!r}")
        primary = _PRIMARY_BY_VALUE.get(str(raw_primary))
        if primary is None:
            raise ValueError(f"outcome #{index}: unknown primary {raw_primary!r}")
        out.append((primary, bool(raw_won)))
    return out


def _print_state(service: BanditService, *, persisted: bool) -> None:
    doc = service.to_doc()
    counts = {key: len(values) for key, values in doc.outcomes.items()}
    print(f"mode: {service.mode}  ·  persisted: {'yes' if persisted else 'no (dry-run)'}")
    if not doc.outcomes and not doc.weights:
        print("no arms: the bandit is empty/inert (every multiplier is 1.0).")
        return
    weights = service.weights()
    print(f"{'primary':<12}{'outcomes':>9}{'share':>10}{'multiplier':>12}")
    for primary in Primary:
        key = primary.value
        print(
            f"{key:<12}{counts.get(key, 0):>9}{weights.get(key, 0.0):>10.4f}"
            f"{service.multiplier(primary):>12.4f}"
        )


async def _refresh(args: argparse.Namespace) -> int:
    settings = get_settings()
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        repo = PrimaryWeightsRepository(db)
        service = await BanditService.load(repo, mode=args.mode)
        print("--- before ---")
        _print_state(service, persisted=True)
        if args.outcomes_json is not None:
            outcomes = _load_outcomes(args.outcomes_json)
            print(f"ingesting {len(outcomes)} labelled outcome(s) from {args.outcomes_json}")
            for primary, won in outcomes:
                service = service.record(primary, won)
        service.refresh(rng=random.Random(args.seed))
        if not args.dry_run:
            await service.save(repo)
        print("--- after ---")
        _print_state(service, persisted=not args.dry_run)
        return 0
    finally:
        await close_db(client)


def main() -> int:
    args = _parse_args()
    return asyncio.run(_refresh(args))


if __name__ == "__main__":
    sys.exit(main())
