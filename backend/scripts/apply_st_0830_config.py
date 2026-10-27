"""Apply plan §9.5: the session-transition block for the 08:30 live judge.

Writes only ``RiskConfig.sessionTransition``; every other risk field is left as the
operator stored it. Routed through the audited ``ConfigService`` so the change lands
in ``config_versions`` with a reason, and dry-run by default.

Run from ``backend/``::

    uv run python scripts/apply_st_0830_config.py            # dry run
    uv run python scripts/apply_st_0830_config.py --apply    # write

Refuses to write while ``trailingStopEnabled`` is true: the plan's structure ends at
TP / stop / the 09:15 time exit only, and trailing moves the stop on every strategy.

Idempotent: a second run finds the target block already stored and writes nothing.
Restart (or let ``--reload`` do it) after applying so the wiring re-resolves.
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
from app.db.models import SessionTransitionConfig
from app.db.repositories import ConfigRepository, ConfigVersionRepository
from app.services.config_service import ConfigService
from app.settings import Settings, get_settings

REASON = "session transition: 08:30 entry, TP 872 / SL 300 pips, live Jev entry judge (plan 9.5)"

#: Plan §6.1. ``takeProfitR`` is blank on purpose: the pip target wins and the old
#: 2R target must not come back if the pips field is ever cleared by accident.
TARGET = SessionTransitionConfig(
    enabled=True,
    entryTimeBroker="08:30",
    exitTimeBroker="09:15",
    minBodyAtr=0.0,
    slPips=300,
    takeProfitPips=872,
    takeProfitR=None,
    entryJudgeMode="live",
    notifySkips=True,
)


async def _run(settings: Settings, *, apply: bool) -> int:
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        repo = ConfigRepository(db)
        stored = await repo.get_current()
        if stored is None:
            print("No stored config; the loop seeds defaults on boot. Nothing to do.")
            return 0

        current = stored.sessionTransition
        diffs = [
            (name, getattr(current, name), getattr(TARGET, name))
            for name in type(TARGET).model_fields
            if getattr(current, name) != getattr(TARGET, name)
        ]
        print(f"stored sessionTransition = {current.model_dump()}")
        if not diffs:
            print("Already at the plan §6.1 block; nothing to write.")
            return 0

        for name, was, now in diffs:
            print(f"  {name}: {was!r} -> {now!r}")
        if stored.trailingStopEnabled:
            print(
                "\nRefusing: trailingStopEnabled is true. This structure exits only at "
                "TP / stop / the time exit; set trailingStopEnabled=false first."
            )
            return 2
        if not apply:
            print("\nDRY RUN: no changes written. Re-run with --apply to commit.")
            return 0

        updated = stored.model_copy(update={"sessionTransition": TARGET})
        service = ConfigService(repo, ConfigVersionRepository(db))
        await service.save(updated, REASON)
        print("\nApplied (audited in config_versions). Restart the backend to re-resolve wiring.")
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
