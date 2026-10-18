"""One-off migration: release the old notional ceiling on risk-based sizing.

The stored ``config`` singleton still carries ``maxPositionPct=10`` from the
old notional ceiling, so every live order is sized at ~0.02 lots regardless of
``riskPerTradePct``. This script sets the validated Option A values
(``maxPositionPct=150``, ``riskPerTradePct=0.5``), drops the stale
``atrPeriod`` key (ATR period has one source of truth: ``StrategyParams``),
and writes the normal ``config_versions`` audit row. At current gold prices the
150% cap still binds, so the effective risk is ~0.30% rather than a literal
0.5%; the point is that the cap no longer starves the position.

Run from ``backend/``::

    uv run python scripts/migrate_risk_config.py
    uv run python scripts/migrate_risk_config.py --dry-run
"""

# ruff: noqa: E402 - app imports follow the sys.path bootstrap
import argparse
import asyncio
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.client import MongoDatabase, close_db, connect_db, get_database
from app.db.collections import CONFIG, CONFIG_ID
from app.db.models import DEFAULT_RISK_CONFIG, ConfigVersion, RiskConfig
from app.db.repositories import ConfigRepository, ConfigVersionRepository
from app.services.config_service import ConfigService
from app.settings import get_settings

REASON = "risk-sized live sizing: maxPositionPct 150, riskPerTradePct 0.5"
NEW_MAX_POSITION_PCT = 150.0
NEW_RISK_PER_TRADE_PCT = 0.5


def migrated_config(cfg: RiskConfig) -> RiskConfig:
    """Return ``cfg`` with the Option A sizing values applied."""
    return cfg.model_copy(
        update={
            "maxPositionPct": NEW_MAX_POSITION_PCT,
            "riskPerTradePct": NEW_RISK_PER_TRADE_PCT,
        }
    )


def _print_change(current: RiskConfig, updated: RiskConfig) -> None:
    print(
        "sizing: "
        f"maxPositionPct {current.maxPositionPct:g} -> {updated.maxPositionPct:g}; "
        f"riskPerTradePct {current.riskPerTradePct:g} -> {updated.riskPerTradePct:g}"
    )


async def migrate(
    service: ConfigService,
    db: MongoDatabase,
    *,
    reason: str = REASON,
) -> ConfigVersion | None:
    """Apply the sizing migration; return the audit version or None when no-op."""
    current = await service.get()
    updated = migrated_config(current)
    version: ConfigVersion | None = None
    if updated == current:
        print("risk config already uses the Option A sizing values; no-op")
    else:
        _print_change(current, updated)
    if updated != current:
        version = await service.save(updated, reason)
        print(f"saved with reason {reason!r}; {len(version.diffs)} diff(s)")
    # ``ConfigRepository.save_current`` uses ``$set``; the deprecated key
    # survives a normal save, so remove it explicitly.
    removed = await db[CONFIG].update_one(
        {"_id": CONFIG_ID}, {"$unset": {"atrPeriod": ""}}
    )
    if removed.modified_count:
        print("removed stale atrPeriod from the stored config")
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
                print("risk config already uses the Option A sizing values; no-op")
            else:
                _print_change(current, updated)
            raw = await db[CONFIG].find_one({"_id": CONFIG_ID}, {"atrPeriod": 1})
            print(
                "stale atrPeriod present; it would be removed"
                if raw is not None and "atrPeriod" in raw
                else "no stale atrPeriod"
            )
            print("dry-run: not saved")
            return 0
        service = ConfigService(config_repo, ConfigVersionRepository(db))
        await migrate(service, db)
        return 0
    finally:
        await close_db(client)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Print the change, do not save.")
    return asyncio.run(_main(parser.parse_args().dry_run))


if __name__ == "__main__":
    sys.exit(main())
