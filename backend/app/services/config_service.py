"""Risk-config load/save plus the ``config_versions`` audit trail.

The current :class:`RiskConfig` lives in the ``config`` singleton; every save
appends a :class:`ConfigVersionDoc` describing the field-level changes. The
service never re-implements range validation: :class:`RiskConfig` already carries
the pydantic ``ge``/``le`` bounds, and constructing a config is the only way in,
so invalid values are rejected before they reach Mongo.

A no-op save (zero diffs) is still persisted and still appended to the audit
trail, with an empty ``diffs`` list. The caller decides whether that is worth
logging; keeping the append unconditional means the version log is a faithful
record of every accepted save rather than a filtered one.
"""

import logging
from uuid import uuid4

from app.db.models import (
    DEFAULT_RISK_CONFIG,
    ConfigDiff,
    ConfigVersion,
    ConfigVersionDoc,
    RiskConfig,
)
from app.db.repositories import ConfigRepository, ConfigVersionRepository
from app.logging_setup import log_extra
from app.timeutil import now_utc, utc_to_epoch_ms

logger = logging.getLogger(__name__)


def _diff_value(value: object) -> str | int | bool:
    """Coerce a config field value into the ``ConfigDiff`` value union.

    ``ConfigDiff.from_``/``to`` accept ``str | int | bool`` only, so a
    non-integral float (e.g. ``kellyFraction=0.25``) is rendered as its string
    form; integral floats collapse to ``int`` and booleans stay booleans.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else str(value)
    return str(value)


class ConfigService:
    """Owns the current risk config and its change history."""

    def __init__(
        self,
        config_repo: ConfigRepository,
        version_repo: ConfigVersionRepository,
    ) -> None:
        self._config_repo = config_repo
        self._version_repo = version_repo

    async def get(self) -> RiskConfig:
        """Return the stored config, seeding and persisting defaults on first run."""
        stored = await self._config_repo.get_current()
        if stored is not None:
            return stored
        await self._config_repo.save_current(DEFAULT_RISK_CONFIG)
        logger.info("Seeded default risk config")
        return DEFAULT_RISK_CONFIG

    async def save(self, cfg: RiskConfig, reason: str) -> ConfigVersion:
        """Persist ``cfg``, append an audit entry, and return the contract version.

        Diffs are computed against the currently stored config. The new config is
        written first, then the version document; the returned ``ConfigVersion``
        carries a freshly generated ``id`` (the stored document has no id field).
        """
        current = await self.get()
        diffs = self.compute_diffs(current, cfg)
        await self._config_repo.save_current(cfg)
        await self._version_repo.append(
            ConfigVersionDoc(
                changedAt=utc_to_epoch_ms(now_utc()),
                diffs=diffs,
                reason=reason,
            )
        )
        logger.info(
            "Risk config saved",
            extra=log_extra(changed_fields=len(diffs), reason=reason),
        )
        return ConfigVersion(
            id=uuid4().hex,
            changedAt=utc_to_epoch_ms(now_utc()),
            diffs=diffs,
            reason=reason,
        )

    @staticmethod
    def compute_diffs(old: RiskConfig, new: RiskConfig) -> list[ConfigDiff]:
        """Return one :class:`ConfigDiff` per changed field, in model field order.

        ``param`` is the model's snake_case field name (e.g. ``risk_per_trade_pct``),
        which is what the audit trail stores. Identical configs yield an empty list.
        """
        diffs: list[ConfigDiff] = []
        for name in RiskConfig.model_fields:
            old_value = getattr(old, name)
            new_value = getattr(new, name)
            if old_value == new_value:
                continue
            # Built through model_validate because ``from_`` is aliased to the
            # Python keyword ``from``; mypy cannot see the alias without the
            # pydantic plugin, which this project does not configure.
            diffs.append(
                ConfigDiff.model_validate(
                    {
                        "param": name,
                        "from": _diff_value(old_value),
                        "to": _diff_value(new_value),
                    }
                )
            )
        return diffs


__all__ = ["ConfigService"]
