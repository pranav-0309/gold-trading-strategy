"""Phase 0 0.2: `atr_period` has exactly ONE source of truth.

`RiskConfig` no longer carries `atrPeriod` (a legacy Mongo doc may still hold
the key; `extra="ignore"` drops it). The single source is `StrategyParams`,
persisted as the `config`-collection singleton `_id="strategy_params"` and
surfaced by `ConfigService.get_strategy_params()`; `resolve_strategy_params()`
returns the persisted doc or `StrategyParams()` defaults.
"""

from app.db.models import DEFAULT_RISK_CONFIG, RiskConfig
from app.main import resolve_strategy_params
from app.services.config_service import (
    STRATEGY_PARAMS_ID,
    ConfigService,
    StrategyParamsRepository,
)
from app.strategy.params import StrategyParams


def test_risk_config_has_no_atr_period() -> None:
    assert "atrPeriod" not in RiskConfig.model_fields
    assert "atrPeriod" not in DEFAULT_RISK_CONFIG.model_dump(by_alias=True)


def test_resolve_defaults_without_persisted_doc() -> None:
    class _NoRepo:
        pass

    service = ConfigService.__new__(ConfigService)  # bypass repo wiring
    service._strategy_params_repo = None  # noqa: SLF001 - test seam
    assert resolve_strategy_params() == StrategyParams()
    assert service.get_strategy_params.__self__ is service
    assert resolve_strategy_params(None) == StrategyParams()


def test_persisted_doc_round_trips_atr_period() -> None:
    import asyncio
    from collections import Counter

    class _FakeCollection:
        def __init__(self) -> None:
            self.docs: Counter[str] = Counter()
            self.docs[STRATEGY_PARAMS_ID] = {"atr_period": 7, "future_knob": True}

        async def find_one(self, query: dict[str, str]) -> dict[str, object] | None:
            doc = self.docs.get(query["_id"])
            return dict(doc, _id=query["_id"]) if doc else None

        async def update_one(
            self, query: dict[str, str], update: dict[str, object], upsert: bool = False
        ) -> None:
            data = dict(update["$set"])
            data.pop("_id", None)
            self.docs[query["_id"]] = data

    async def _run() -> tuple[StrategyParams, StrategyParams, StrategyParams]:
        repo = StrategyParamsRepository(_FakeCollection())  # type: ignore[arg-type]
        service = ConfigService.__new__(ConfigService)
        service._strategy_params_repo = repo  # noqa: SLF001 - test seam
        resolved = await service.get_strategy_params()
        # Save a different value, re-read through the same repo.
        await repo.save(StrategyParams(atr_period=9))
        again = await repo.get()
        defaults = resolve_strategy_params()  # no-arg path stays default
        assert again is not None
        return resolved, again, defaults

    resolved, saved, defaults = asyncio.run(_run())
    assert resolved.atr_period == 7
    assert resolved == StrategyParams(atr_period=7)  # unknown keys dropped
    assert saved.atr_period == 9
    assert defaults == StrategyParams()
