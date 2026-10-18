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
from dataclasses import asdict, fields
from typing import Any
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
from app.strategy.params import StrategyParams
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


#: Singleton ``_id`` of the StrategyParams document in the ``config`` collection.
STRATEGY_PARAMS_ID = "strategy_params"


def risk_size_is_notional_capped(cfg: RiskConfig) -> bool:
    """True when the legacy 10% notional ceiling is starving risk-based sizing.

    The old default ``maxPositionPct=10`` was a catastrophe guard misused as a
    sizing lever: on gold it caps ordinary trades at ~0.02 lots, so
    ``riskPerTradePct`` never binds. This predicate only drives a startup
    warning; the migration script performs the actual fix.
    """
    return cfg.riskPerTradePct > 0 and cfg.maxPositionPct <= 10


def _strategy_params_from_doc(doc: dict[str, Any]) -> StrategyParams:
    """Build ``StrategyParams`` from a stored document, dropping unknown keys.

    Tolerant by design: a document stored by a newer/older schema revision may
    carry fields the current dataclass does not define; ``getattr`` skips them
    instead of crashing boot.
    """
    names = {f.name for f in fields(StrategyParams)}
    filtered = {
        key: value for key, value in doc.items() if key in names and not key.startswith("_")
    }
    try:
        return StrategyParams(**filtered)
    except (TypeError, ValueError):
        return StrategyParams()


def _strategy_params_to_doc(params: StrategyParams) -> dict[str, Any]:
    """Serialize ``StrategyParams`` (nested tuples/dataclasses incl.) to plain dict."""
    dumped = asdict(params)
    return {key: dumped[key] for key in [f.name for f in fields(StrategyParams)]}


class StrategyParamsRepository:
    """The ``config`` singleton holding the live :class:`StrategyParams` doc."""

    def __init__(self, collection: Any) -> None:
        self._collection = collection

    async def get(self) -> StrategyParams | None:
        try:
            document = await self._collection.find_one({"_id": STRATEGY_PARAMS_ID})
        except Exception:
            return None
        if document is None:
            return None
        return _strategy_params_from_doc(dict(document))

    async def save(self, params: StrategyParams) -> None:
        await self._collection.update_one(
            {"_id": STRATEGY_PARAMS_ID},
            {"$set": _strategy_params_to_doc(params)},
            upsert=True,
        )


class ConfigService:
    """Owns the current risk config and its change history."""

    def __init__(
        self,
        config_repo: ConfigRepository,
        version_repo: ConfigVersionRepository,
        strategy_params_repo: StrategyParamsRepository | None = None,
    ) -> None:
        self._config_repo = config_repo
        self._version_repo = version_repo
        #: The single persisted StrategyParams doc (``config`` collection,
        #: ``_id="strategy_params"``) — the ONE source of truth for atr_period
        #: after Phase 0 0.2 removed ``RiskConfig.atrPeriod``. Optional: when
        #: the caller does not wire one, params resolve to defaults.
        self._strategy_params_repo = strategy_params_repo
        #: One warning per process, not one per per-trade config read.
        self._size_cap_warned = False

    async def get(self) -> RiskConfig:
        """Return the stored config, seeding and persisting defaults on first run."""
        stored = await self._config_repo.get_current()
        if stored is not None:
            if not self._size_cap_warned and risk_size_is_notional_capped(stored):
                logger.warning(
                    "Risk sizing is capped by notional; effective risk is far below target",
                    extra=log_extra(
                        max_position_pct=stored.maxPositionPct,
                        risk_per_trade_pct=stored.riskPerTradePct,
                    ),
                )
                self._size_cap_warned = True
            return stored
        await self._config_repo.save_current(DEFAULT_RISK_CONFIG)
        logger.info("Seeded default risk config")
        return DEFAULT_RISK_CONFIG

    async def get_strategy_params(self) -> StrategyParams:
        """Return the persisted live StrategyParams, or defaults when absent/unreadable.

        Defensive: a missing repo or a Mongo read failure degrades to
        ``StrategyParams()`` so boot never crashes on a config read.
        """
        try:
            repo = getattr(self, "_strategy_params_repo", None)
            if repo is None:
                return StrategyParams()
            return await repo.get() or StrategyParams()
        except Exception:  # pragma: no cover - defensive
            return StrategyParams()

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


__all__ = [
    "STRATEGY_PARAMS_ID",
    "ConfigService",
    "StrategyParamsRepository",
    "_strategy_params_from_doc",
    "risk_size_is_notional_capped",
]
