"""One-off config migrations: weekend flatten/cutoff pre-close values."""

from __future__ import annotations

from app.db.client import MongoDatabase
from app.db.models import DEFAULT_RISK_CONFIG
from app.db.repositories import ConfigRepository, ConfigVersionRepository
from app.services.config_service import ConfigService
from scripts.migrate_weekend_config import NEW_CUTOFF, NEW_FLAT, migrate, migrated_config

LEGACY = DEFAULT_RISK_CONFIG.model_copy(
    update={"weekendFlatTimeGMT": "21:45 Friday", "fridayEntryCutoffGMT": "21:30"}
)


def test_migrated_config_rewrites_both_weekend_fields() -> None:
    updated = migrated_config(LEGACY)
    assert updated.weekendFlatTimeGMT == NEW_FLAT == "20:30 Friday"
    assert updated.fridayEntryCutoffGMT == NEW_CUTOFF == "20:00"
    # Everything else is preserved byte-for-byte.
    assert updated.riskPerTradePct == LEGACY.riskPerTradePct
    assert updated.maxPositionPct == LEGACY.maxPositionPct
    assert updated.strategyMethod == LEGACY.strategyMethod


def test_migrated_config_is_idempotent() -> None:
    once = migrated_config(LEGACY)
    assert migrated_config(once) == once


def test_migrated_config_preserves_custom_weekend_values() -> None:
    custom = DEFAULT_RISK_CONFIG.model_copy(
        update={"weekendFlatTimeGMT": "20:15 Friday", "fridayEntryCutoffGMT": "19:45"}
    )
    assert migrated_config(custom) == custom


async def test_migration_writes_audit_row(test_db: MongoDatabase) -> None:
    service = ConfigService(ConfigRepository(test_db), ConfigVersionRepository(test_db))
    await service.save(LEGACY, "seed legacy weekend values")

    version = await migrate(service, reason="test migration")
    assert version is not None
    assert {diff.param for diff in version.diffs} == {
        "weekendFlatTimeGMT",
        "fridayEntryCutoffGMT",
    }
    stored = await service.get()
    assert stored.weekendFlatTimeGMT == "20:30 Friday"
    assert stored.fridayEntryCutoffGMT == "20:00"

    # A second run is a no-op (no extra audit row).
    assert await migrate(service, reason="test migration") is None
