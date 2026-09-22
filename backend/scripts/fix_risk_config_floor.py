"""One-off repair: raise the stored ``maxPositionPct`` floor to the code default.

Background: the live ``config`` singleton still carries ``maxPositionPct=3``.
The engine floors a computed size at ``volume_min`` (0.01 lots) and then applies
the max-notional gate *after* that floor (``app/risk/engine.py`` gate 6), so with
gold near $4.3k and contract size 100 one minimum lot is ~4.36% of a $100k
equity -- above the 3% cap. Every entry is therefore vetoed with
``gate=max_notional`` and no trade is ever placed.

The code default was raised to 10 (commit 3793891) but the already-persisted
Mongo config was never migrated, so the running loop still reads 3. This script
bumps only ``maxPositionPct`` when it is below the default, leaving every other
operator-set field untouched, and routes the write through the audited
``ConfigService`` so the change shows up in ``config_versions``.

Run from ``backend/``::

    uv run python scripts/fix_risk_config_floor.py            # dry run
    uv run python scripts/fix_risk_config_floor.py --apply    # write

Idempotent: the guard is ``stored.maxPositionPct < DEFAULT_RISK_CONFIG.maxPositionPct``,
so once raised a re-run is a no-op.
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import asyncio
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.client import close_db, connect_db, get_database
from app.db.models import DEFAULT_RISK_CONFIG
from app.db.repositories import ConfigRepository, ConfigVersionRepository
from app.services.config_service import ConfigService
from app.settings import Settings, get_settings

REASON = "migrate maxPositionPct to the code default (min-lot notional floor)"


async def _run(settings: Settings, *, apply: bool) -> int:
    target = DEFAULT_RISK_CONFIG.maxPositionPct
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        repo = ConfigRepository(db)
        stored = await repo.get_current()
        if stored is None:
            print("No stored config; the loop will seed defaults on boot. Nothing to do.")
            return 0

        current = stored.maxPositionPct
        print(f"stored maxPositionPct = {current} (code default = {target})")
        if current >= target:
            print("Already at or above the default; nothing to do.")
            return 0
        if not apply:
            print(f"\nDRY RUN: would raise maxPositionPct {current} -> {target}.")
            print("No changes written. Re-run with --apply to commit.")
            return 0

        updated = stored.model_copy(update={"maxPositionPct": target})
        service = ConfigService(repo, ConfigVersionRepository(db))
        await service.save(updated, REASON)
        print(f"Raised maxPositionPct {current} -> {target} (audited in config_versions).")
        return 0
    finally:
        await close_db(client)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Write the change (default: dry run).")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    return asyncio.run(_run(get_settings(), apply=args.apply))


if __name__ == "__main__":
    sys.exit(main())
