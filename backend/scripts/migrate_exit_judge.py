"""One-off migration: enable the bounded Jev exit judge on this account.

The user requested Jev live from day one. ``RiskConfig.exitJudgeMode`` defaults
to ``off`` for fresh installs; this script flips the stored config to ``live``
through ``ConfigService.save`` (normal audit row). The hard bounds remain in
code: no SL/TP/lot changes, max 32 bars, 24-bar loss grace, -0.5R floor, and a
deterministic fallback on timeout/low confidence.

Run from ``backend/``::

    uv run python scripts/migrate_exit_judge.py
    uv run python scripts/migrate_exit_judge.py --dry-run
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

REASON = "enable bounded Jev exit judge live"
MODE = "live"


def migrated_config(cfg: RiskConfig) -> RiskConfig:
    """Return ``cfg`` with the live exit-judge mode."""
    return cfg.model_copy(update={"exitJudgeMode": MODE})


async def migrate(
    service: ConfigService, *, reason: str = REASON
) -> ConfigVersion | None:
    """Apply the Jev-live migration; return the audit version or None when no-op."""
    current = await service.get()
    updated = migrated_config(current)
    if updated == current:
        print("exit judge is already live; no-op")
        return None
    print(f"exitJudgeMode: {current.exitJudgeMode!r} -> {updated.exitJudgeMode!r}")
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
            current = await config_repo.get_current() or DEFAULT_RISK_CONFIG
            updated = migrated_config(current)
            if updated == current:
                print("exit judge is already live; no-op")
            else:
                print(f"exitJudgeMode: {current.exitJudgeMode!r} -> {updated.exitJudgeMode!r}")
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
