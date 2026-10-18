"""One-off migration: flatten before the broker's 21:00 UTC Friday close.

The stored ``config`` singleton may still carry the old ``21:45 Friday``
flatten and ``21:30`` entry cutoff. The broker's last Friday M15 bar is
20:45 UTC, so both values fire after the market is already closed. This
script rewrites them to ``20:30 Friday`` / ``20:00`` through
:class:`~app.services.config_service.ConfigService`, which appends the normal
``config_versions`` audit row.

Run from ``backend/``::

    uv run python scripts/migrate_weekend_config.py
    uv run python scripts/migrate_weekend_config.py --dry-run
"""

# ruff: noqa: E402 - app imports follow the sys.path bootstrap
import argparse
import asyncio
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.client import close_db, connect_db, get_database
from app.db.models import DEFAULT_RISK_CONFIG, ConfigVersion, RiskConfig
from app.db.repositories import ConfigRepository, ConfigVersionRepository
from app.services.config_service import ConfigService
from app.settings import get_settings

REASON = "flatten before broker 21:00 UTC Friday close"
NEW_FLAT = "20:30 Friday"
NEW_CUTOFF = "20:00"
LEGACY_FLAT = ("21:45 Friday", "21:45")
LEGACY_CUTOFF = ("21:30",)


def migrated_config(cfg: RiskConfig) -> RiskConfig:
    """Return ``cfg`` with legacy weekend values replaced; custom values kept."""
    updates: dict[str, str] = {}
    if cfg.weekendFlatTimeGMT in LEGACY_FLAT:
        updates["weekendFlatTimeGMT"] = NEW_FLAT
    if cfg.fridayEntryCutoffGMT in LEGACY_CUTOFF:
        updates["fridayEntryCutoffGMT"] = NEW_CUTOFF
    return cfg.model_copy(update=updates)


async def migrate(
    service: ConfigService, *, reason: str = REASON, dry_run: bool = False
) -> ConfigVersion | None:
    """Apply the weekend migration; return the audit version or None when no-op."""
    current = await service.get()
    updated = migrated_config(current)
    if updated == current:
        print("config already uses the pre-close weekend times; no-op")
        return None
    print(
        "weekend flatten: "
        f"{current.weekendFlatTimeGMT!r} -> {updated.weekendFlatTimeGMT!r}; "
        f"Friday cutoff: {current.fridayEntryCutoffGMT!r} -> "
        f"{updated.fridayEntryCutoffGMT!r}"
    )
    if dry_run:
        print("dry-run: not saved")
        return None
    version = await service.save(updated, reason)
    print(f"saved with reason {reason!r}; {len(version.diffs)} diff(s)")
    return version


async def _main(dry_run: bool) -> int:
    settings = get_settings()
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        config_repo = ConfigRepository(db)
        if dry_run:
            # Read-only: ConfigService.get() would seed defaults on an empty DB.
            current = await config_repo.get_current() or DEFAULT_RISK_CONFIG
            updated = migrated_config(current)
            if updated == current:
                print("config already uses the pre-close weekend times; no-op")
            else:
                print(
                    "weekend flatten: "
                    f"{current.weekendFlatTimeGMT!r} -> {updated.weekendFlatTimeGMT!r}; "
                    f"Friday cutoff: {current.fridayEntryCutoffGMT!r} -> "
                    f"{updated.fridayEntryCutoffGMT!r}"
                )
            print("dry-run: not saved")
            return 0
        service = ConfigService(config_repo, ConfigVersionRepository(db))
        await migrate(service)
        return 0
    finally:
        await close_db(client)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Print the change, do not save.")
    return asyncio.run(_main(parser.parse_args().dry_run))


if __name__ == "__main__":
    sys.exit(main())
