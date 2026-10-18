"""Tests for the service layer: broadcaster, runtime state, config, and account.

The repository-backed services run against the local MongoDB service through the
shared ``test_db`` fixture (a clean, session-unique database dropped after every
test); the fixture skips when Mongo is unreachable. The broadcaster is pure
in-process and needs no database.

Helpers for building the frozen broker/config value types live here on purpose:
``conftest.py`` is owned by the foundation wave and must not be edited.
"""

from datetime import timedelta
from typing import Literal

import pytest
from pydantic import ValidationError

from app.broker.base import AccountData, PositionData, SymbolSpec
from app.db.client import MongoDatabase
from app.db.models import DEFAULT_RISK_CONFIG, RiskConfig
from app.db.repositories import (
    ConfigRepository,
    ConfigVersionRepository,
    RuntimeStateRepository,
)
from app.services.account import AccountService
from app.services.broadcaster import Broadcaster, StreamEventEnvelope
from app.services.config_service import ConfigService, risk_size_is_notional_capped
from app.services.runtime_state import RuntimeStateService
from app.timeutil import now_utc

GOLD = "XAUUSD-VIP"
EPOCH_MS = 1_700_000_000_000


def make_config(**overrides: object) -> RiskConfig:
    """Build a ``RiskConfig`` from the defaults with ``overrides`` applied.

    Constructed through the model (not ``model_copy``) so the pydantic range
    bounds are enforced, which is what the out-of-range test relies on.
    """
    return RiskConfig(**{**DEFAULT_RISK_CONFIG.model_dump(), **overrides})


def make_account(balance: float = 100_000.0, equity: float = 100_000.0) -> AccountData:
    """Build an ``AccountData`` snapshot with the given balance/equity."""
    return AccountData(
        login=1,
        balance=balance,
        equity=equity,
        margin=0.0,
        currency="USD",
        server="test",
    )


def make_position(
    *,
    ticket: int = 1,
    symbol: str = GOLD,
    side: Literal["long", "short"] = "long",
    volume: float = 0.1,
    price_open: float = 2000.0,
    sl: float = 1990.0,
    tp: float = 2020.0,
    time_ms: int = EPOCH_MS,
    profit: float = 0.0,
    swap: float = 0.0,
) -> PositionData:
    """Build a ``PositionData`` with sensible gold defaults."""
    return PositionData(
        ticket=ticket,
        symbol=symbol,
        side=side,
        volume=volume,
        price_open=price_open,
        sl=sl,
        tp=tp,
        time_ms=time_ms,
        profit=profit,
        swap=swap,
    )


def make_spec(symbol: str = GOLD, contract_size: float = 100.0) -> SymbolSpec:
    """Build a ``SymbolSpec`` whose only interesting field is ``contract_size``."""
    return SymbolSpec(
        symbol=symbol,
        digits=2,
        point=0.01,
        contract_size=contract_size,
        tick_value=1.0,
        volume_min=0.01,
        volume_step=0.01,
        visible=True,
    )


def make_runtime(db: MongoDatabase) -> RuntimeStateService:
    """Build a ``RuntimeStateService`` over a fresh repository on ``db``."""
    return RuntimeStateService(RuntimeStateRepository(db))


def make_config_service(db: MongoDatabase) -> ConfigService:
    """Build a ``ConfigService`` over fresh repositories on ``db``."""
    return ConfigService(ConfigRepository(db), ConfigVersionRepository(db))


# ---------------------------------------------------------------------------
# Broadcaster
# ---------------------------------------------------------------------------


async def test_broadcaster_publish_reaches_subscriber() -> None:
    broadcaster = Broadcaster()
    sub = broadcaster.subscribe()
    event = StreamEventEnvelope(type="tick", payload={"bid": 2000.0})

    broadcaster.publish(event)

    assert await sub.get() == event


async def test_broadcaster_drops_when_queue_full() -> None:
    broadcaster = Broadcaster(queue_size=2)
    sub = broadcaster.subscribe()

    for i in range(5):
        broadcaster.publish(StreamEventEnvelope(type="tick", payload={"i": i}))

    assert broadcaster.dropped_events() == 3
    assert sub.qsize == 2


async def test_broadcaster_publish_with_no_subscribers_is_noop() -> None:
    broadcaster = Broadcaster()

    broadcaster.publish(StreamEventEnvelope(type="tick", payload={}))

    assert broadcaster.subscriber_count == 0
    assert broadcaster.dropped_events() == 0


async def test_unsubscribe_stops_delivery() -> None:
    broadcaster = Broadcaster()
    sub = broadcaster.subscribe()
    broadcaster.publish(StreamEventEnvelope(type="tick", payload={"i": 1}))
    assert await sub.get() is not None

    broadcaster.unsubscribe(sub)
    broadcaster.publish(StreamEventEnvelope(type="tick", payload={"i": 2}))

    assert sub.get_nowait() is None


# ---------------------------------------------------------------------------
# RuntimeStateService
# ---------------------------------------------------------------------------


async def test_runtime_defaults_on_empty_db(test_db: MongoDatabase) -> None:
    runtime = make_runtime(test_db)

    await runtime.load()

    assert runtime.system_state == "running"
    assert runtime.peak_equity == 0.0
    assert runtime.day_baseline is None


async def test_peak_equity_tracks_running_max(test_db: MongoDatabase) -> None:
    runtime = make_runtime(test_db)

    await runtime.observe_equity(100.0)
    await runtime.observe_equity(120.0)
    await runtime.observe_equity(90.0)

    assert runtime.peak_equity == 120.0


async def test_day_baseline_set_then_stable_within_day(test_db: MongoDatabase) -> None:
    runtime = make_runtime(test_db)

    await runtime.observe_equity(100_000.0)
    assert runtime.day_baseline == 100_000.0

    await runtime.observe_equity(120_000.0)
    assert runtime.day_baseline == 100_000.0


async def test_pause_and_resume_persist_across_reload(test_db: MongoDatabase) -> None:
    runtime = make_runtime(test_db)
    await runtime.pause("kill switch")

    reloaded = make_runtime(test_db)
    await reloaded.load()
    assert reloaded.system_state == "paused"
    snapshot = await reloaded.snapshot()
    assert snapshot.pausedReason == "kill switch"
    assert snapshot.pausedAt is not None

    await reloaded.resume()

    resumed = make_runtime(test_db)
    await resumed.load()
    assert resumed.system_state == "running"
    resumed_snapshot = await resumed.snapshot()
    assert resumed_snapshot.pausedAt is None
    assert resumed_snapshot.pausedReason is None


async def test_drawdown_pct_floor_and_formula(test_db: MongoDatabase) -> None:
    runtime = make_runtime(test_db)
    await runtime.observe_equity(100.0)

    assert runtime.drawdown_pct(90.0) == pytest.approx(10.0)
    assert runtime.drawdown_pct(110.0) == 0.0

    fresh = make_runtime(test_db)
    assert fresh.peak_equity == 0
    assert fresh.drawdown_pct(90.0) == 0.0


# ---------------------------------------------------------------------------
# ConfigService
# ---------------------------------------------------------------------------


async def test_get_seeds_defaults_on_first_run(test_db: MongoDatabase) -> None:
    service = make_config_service(test_db)

    first = await service.get()
    second = await service.get()

    assert first == DEFAULT_RISK_CONFIG
    assert second == DEFAULT_RISK_CONFIG


async def test_save_persists_and_appends_version(test_db: MongoDatabase) -> None:
    service = make_config_service(test_db)
    updated = make_config(riskPerTradePct=2.5)

    version = await service.save(updated, reason="test")

    assert version.reason == "test"
    assert len(version.diffs) == 1
    diff = version.diffs[0]
    assert diff.param == "riskPerTradePct"
    assert diff.from_ == "0.5"
    assert diff.to == "2.5"

    reloaded = make_config_service(test_db)
    assert (await reloaded.get()).riskPerTradePct == 2.5
    versions = await ConfigVersionRepository(test_db).list_recent()
    assert len(versions) == 1


def test_risk_size_notional_cap_predicate() -> None:
    assert risk_size_is_notional_capped(
        make_config(maxPositionPct=10.0, riskPerTradePct=1.0)
    )
    assert not risk_size_is_notional_capped(
        make_config(maxPositionPct=150.0, riskPerTradePct=1.0)
    )
    assert not risk_size_is_notional_capped(
        make_config(maxPositionPct=10.0, riskPerTradePct=0.0)
    )


async def test_capped_notional_warns_once(
    test_db: MongoDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    service = make_config_service(test_db)
    capped = make_config(maxPositionPct=10.0, riskPerTradePct=1.0)
    await service.save(capped, "seed capped notional")

    with caplog.at_level("WARNING"):
        await service.get()
        await service.get()

    assert caplog.text.count("capped by notional") == 1


async def test_noop_save_yields_empty_diffs(test_db: MongoDatabase) -> None:
    service = make_config_service(test_db)

    version = await service.save(make_config(), reason="noop")

    assert version.diffs == []


async def test_compute_diffs_reports_each_changed_field() -> None:
    old = make_config()
    new = make_config(riskPerTradePct=2, coolingOffHours=12)

    diffs = ConfigService.compute_diffs(old, new)

    assert len(diffs) == 2
    assert diffs[0].param == "riskPerTradePct"
    assert diffs[0].from_ == "0.5"
    assert diffs[0].to == 2
    assert diffs[1].param == "coolingOffHours"
    assert diffs[1].from_ == 24
    assert diffs[1].to == 12


async def test_compute_diffs_renders_strategy_method_as_strings() -> None:
    """P2-1: the ConfigDiff string path renders the method change verbatim."""
    old = make_config(strategyMethod="multi_agent")
    new = make_config(strategyMethod="detector_only")

    diffs = ConfigService.compute_diffs(old, new)

    assert len(diffs) == 1
    assert diffs[0].param == "strategyMethod"
    assert diffs[0].from_ == "multi_agent"
    assert diffs[0].to == "detector_only"


async def test_save_rejects_out_of_range() -> None:
    with pytest.raises(ValidationError):
        make_config(riskPerTradePct=101)


# ---------------------------------------------------------------------------
# AccountService
# ---------------------------------------------------------------------------


async def test_summarize_maps_account_fields(test_db: MongoDatabase) -> None:
    runtime = make_runtime(test_db)
    config = make_config_service(test_db)
    cfg = make_config(dailyLossCapPct=7, drawdownGatePct=8, openRiskCapPct=9)
    await config.save(cfg, reason="test")
    service = AccountService(runtime, config)

    summary = await service.summarize(make_account(), [], {})

    assert summary.balance == 100_000.0
    assert summary.equity == 100_000.0
    assert summary.dailyLossCapPct == 7
    assert summary.drawdownGatePct == 8
    assert summary.openRiskCapPct == 9


async def test_open_risk_pct_computed_from_sl_distance(test_db: MongoDatabase) -> None:
    runtime = make_runtime(test_db)
    config = make_config_service(test_db)
    service = AccountService(runtime, config)
    position = make_position(price_open=2000.0, sl=1990.0, volume=0.1)

    summary = await service.summarize(
        make_account(equity=100_000.0), [position], {GOLD: make_spec(contract_size=100.0)}
    )

    assert summary.openRiskPct == pytest.approx(0.1)


async def test_open_risk_ignores_positions_without_sl(test_db: MongoDatabase) -> None:
    runtime = make_runtime(test_db)
    config = make_config_service(test_db)
    service = AccountService(runtime, config)
    position = make_position(price_open=2000.0, sl=0.0, volume=0.1)

    summary = await service.summarize(
        make_account(equity=100_000.0), [position], {GOLD: make_spec(contract_size=100.0)}
    )

    assert summary.openRiskPct == 0.0


async def test_daily_pnl_uses_day_baseline(test_db: MongoDatabase) -> None:
    runtime = make_runtime(test_db)
    config = make_config_service(test_db)
    service = AccountService(runtime, config)
    await runtime.observe_equity(100_000.0)

    summary = await service.summarize(make_account(equity=99_000.0), [], {})

    assert summary.dailyPnl == -1000.0


async def test_drawdown_pct_flows_from_runtime(test_db: MongoDatabase) -> None:
    runtime = make_runtime(test_db)
    config = make_config_service(test_db)
    service = AccountService(runtime, config)
    await runtime.observe_equity(100_000.0)

    summary = await service.summarize(make_account(equity=95_000.0), [], {})

    assert summary.drawdownPct == pytest.approx(5.0)


async def test_to_position_maps_all_fields(test_db: MongoDatabase) -> None:
    runtime = make_runtime(test_db)
    config = make_config_service(test_db)
    service = AccountService(runtime, config)
    position = make_position(
        ticket=123,
        side="long",
        volume=0.1,
        price_open=2000.0,
        sl=1990.0,
        tp=2020.0,
        time_ms=EPOCH_MS,
        profit=50.0,
        swap=-2.0,
    )

    mapped = service.to_position(position, current_price=2005.0, equity=100_000.0)

    assert mapped.id == "123"
    assert mapped.direction == "long"
    assert mapped.lots == 0.1
    assert mapped.entry == 2000.0
    assert mapped.sl == 1990.0
    assert mapped.tp == 2020.0
    assert mapped.openedAt == EPOCH_MS
    assert mapped.pnl == 48.0
    assert mapped.currentPrice == 2005.0
    assert mapped.pnlPct == pytest.approx(48.0 / 100_000.0 * 100)


# ---------------------------------------------------------------------------
# RuntimeStateService: live drawdown-cooldown latch (parity with the backtest)
# ---------------------------------------------------------------------------


async def test_observe_equity_expires_cooldown_and_resets_peak(
    test_db: MongoDatabase,
) -> None:
    runtime = make_runtime(test_db)
    await runtime.observe_equity(100_000.0)
    assert runtime.peak_equity == 100_000.0

    # Arm a cooldown that is already in the past (25h ago + 24h default = expired):
    # the frozen 100k peak can never be revisited, so the next observation resets
    # the baseline to current equity and clears the latch.
    await runtime.arm_drawdown_cooldown(now_utc() - timedelta(hours=25))
    await runtime.observe_equity(94_000.0)

    assert runtime.peak_equity == 94_000.0
    assert runtime.drawdown_cooldown_until is None
    assert runtime.drawdown_pct(94_000.0) == 0.0


async def test_drawdown_cooldown_persists_across_reload(test_db: MongoDatabase) -> None:
    runtime = make_runtime(test_db)
    await runtime.observe_equity(100_000.0)
    await runtime.arm_drawdown_cooldown(now_utc())
    armed = runtime.drawdown_cooldown_until
    assert armed is not None

    reloaded = make_runtime(test_db)
    await reloaded.load()

    assert reloaded.drawdown_cooldown_until is not None
