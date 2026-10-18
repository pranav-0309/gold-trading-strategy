"""One-off config migrations: weekend flatten/cutoff pre-close values."""

from __future__ import annotations

from app.db.client import MongoDatabase
from app.db.collections import CONFIG, CONFIG_ID
from app.db.models import DEFAULT_RISK_CONFIG
from app.db.repositories import ConfigRepository, ConfigVersionRepository
from app.services.config_service import ConfigService
from scripts.migrate_exit_judge import (
    migrate as migrate_exit_judge,
)
from scripts.migrate_exit_judge import (
    migrated_config as migrated_exit_judge_config,
)
from scripts.migrate_risk_config import (
    migrate as migrate_risk_config,
)
from scripts.migrate_risk_config import (
    migrated_config as migrated_risk_config,
)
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


RISK_LEGACY = DEFAULT_RISK_CONFIG.model_copy(
    update={"maxPositionPct": 10.0, "riskPerTradePct": 1.0}
)


def test_exit_judge_migration_sets_live() -> None:
    assert DEFAULT_RISK_CONFIG.exitJudgeMode == "off"
    assert migrated_exit_judge_config(DEFAULT_RISK_CONFIG).exitJudgeMode == "live"


async def test_exit_judge_migration_writes_an_audit_row(test_db: MongoDatabase) -> None:
    service = ConfigService(ConfigRepository(test_db), ConfigVersionRepository(test_db))
    version = await migrate_exit_judge(service)
    assert version is not None
    assert [diff.param for diff in version.diffs] == ["exitJudgeMode"]
    assert (await service.get()).exitJudgeMode == "live"
    assert await migrate_exit_judge(service) is None


def test_risk_migration_sets_option_a_and_preserves_other_fields() -> None:
    legacy = RISK_LEGACY.model_copy(update={"atrSlMultiplier": 1.7})
    updated = migrated_risk_config(legacy)
    assert updated.maxPositionPct == 150.0
    assert updated.riskPerTradePct == 0.5
    assert updated.atrSlMultiplier == 1.7
    assert updated.riskReward == legacy.riskReward
    assert updated.strategyMethod == legacy.strategyMethod


async def test_risk_migration_writes_audit_and_drops_stale_atr_period(
    test_db: MongoDatabase,
) -> None:
    collection = test_db[CONFIG]
    await collection.update_one(
        {"_id": CONFIG_ID},
        {"$set": {**RISK_LEGACY.model_dump(by_alias=True), "atrPeriod": 3}},
        upsert=True,
    )
    service = ConfigService(ConfigRepository(test_db), ConfigVersionRepository(test_db))

    version = await migrate_risk_config(service, test_db)
    assert version is not None
    assert {diff.param for diff in version.diffs} == {
        "maxPositionPct",
        "riskPerTradePct",
    }
    stored = await service.get()
    assert stored.maxPositionPct == 150.0
    assert stored.riskPerTradePct == 0.5
    document = await collection.find_one({"_id": CONFIG_ID})
    assert document is not None
    assert "atrPeriod" not in document

    # Idempotent: no new audit row, and the stale key stays gone.
    assert await migrate_risk_config(service, test_db) is None
    versions = await ConfigVersionRepository(test_db).list_recent()
    assert len(versions) == 1
    document = await collection.find_one({"_id": CONFIG_ID})
    assert document is not None and "atrPeriod" not in document
