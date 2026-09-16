"""Engine/account agreement tests (plan §5.7, §12 "Account refactor" row).

``AccountService.summarize`` must report the same open-risk, drawdown-pct, and
daily-P&L semantics the risk engine gates on:

* aggregate open risk == ``open_risk_usd`` / equity * 100 (per-ticket, never
  netted; SL-less and unknown-spec positions contribute 0);
* drawdown-pct == peak-equity formula shared with the engine's drawdown gate;
* daily-PnL == equity − day baseline, the baseline the daily-loss gate reads.

Stubs stand in for the Mongo-backed services so these tests run with no DB:
``conftest.py`` is foundation-owned and must not be edited.
"""

from __future__ import annotations

import logging
from typing import Literal

import pytest

from app.broker.base import AccountData, PositionData, SymbolSpec
from app.db.models import DEFAULT_RISK_CONFIG, RiskConfig
from app.risk.engine import open_risk_usd
from app.services.account import AccountService

GOLD = "XAUUSD-VIP"
EPOCH_MS = 1_700_000_000_000


class StubRuntime:
    """Minimal runtime-state double: baseline + peak-equity formula only."""

    def __init__(
        self,
        day_baseline: float | None = None,
        peak_equity: float = 0.0,
    ) -> None:
        self._baseline = day_baseline
        self._peak = peak_equity

    @property
    def day_baseline(self) -> float | None:
        return self._baseline

    def drawdown_pct(self, equity: float) -> float:
        if self._peak <= 0:
            return 0.0
        return max(0.0, (self._peak - equity) / self._peak * 100)


class StubConfig:
    """Config double returning a fixed ``RiskConfig``."""

    def __init__(self, cfg: RiskConfig | None = None) -> None:
        self._cfg = cfg or DEFAULT_RISK_CONFIG

    async def get(self) -> RiskConfig:
        return self._cfg


def make_account(balance: float = 100_000.0, equity: float = 100_000.0) -> AccountData:
    return AccountData(
        login=1, balance=balance, equity=equity, margin=0.0, currency="USD", server="t"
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
) -> PositionData:
    return PositionData(
        ticket=ticket,
        symbol=symbol,
        side=side,
        volume=volume,
        price_open=price_open,
        sl=sl,
        tp=tp,
        time_ms=EPOCH_MS,
        profit=0.0,
        swap=0.0,
    )


def make_spec(symbol: str = GOLD, contract_size: float = 100.0) -> SymbolSpec:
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


def make_service(
    day_baseline: float | None = None, peak_equity: float = 0.0
) -> AccountService:
    return AccountService(StubRuntime(day_baseline, peak_equity), StubConfig())  # type: ignore[arg-type]


async def test_open_risk_agrees_with_engine_on_crafted_portfolio() -> None:
    positions = [
        make_position(ticket=1, price_open=2000.0, sl=1990.0, volume=0.1),
        make_position(ticket=2, price_open=2010.0, sl=2005.0, volume=0.2),
        make_position(ticket=3, price_open=2000.0, sl=0.0, volume=5.0),  # SL-less → 0
    ]
    specs = {GOLD: make_spec()}
    equity = 100_000.0
    service = make_service()

    summary = await service.summarize(make_account(equity=equity), positions, specs)

    expected = open_risk_usd(positions, specs) / equity * 100
    # 10pt*100*0.1=100 + 5pt*100*0.2=100 → 200/100000*100 = 0.2
    assert expected == pytest.approx(0.2)
    assert summary.openRiskPct == pytest.approx(expected)


async def test_sl_less_positions_contribute_zero() -> None:
    positions = [make_position(ticket=9, price_open=2000.0, sl=0.0, volume=2.0)]
    specs = {GOLD: make_spec()}
    service = make_service()

    assert open_risk_usd(positions, specs) == 0.0
    summary = await service.summarize(make_account(), positions, specs)
    assert summary.openRiskPct == 0.0


async def test_missing_spec_warns_without_crashing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    positions = [make_position(ticket=7, symbol="UNKNOWN")]
    service = make_service()

    with caplog.at_level(logging.WARNING, logger="app.services.account"):
        summary = await service.summarize(make_account(), positions, {})

    assert summary.openRiskPct == 0.0
    assert any(
        "Missing symbol spec" in rec.message for rec in caplog.records
    ), "expected a missing-spec warning, got none"
    # SL-less + unknown symbol must not warn: nothing to count, nothing missing.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.services.account"):
        summary = await service.summarize(
            make_account(), [make_position(ticket=8, symbol="UNKNOWN", sl=0.0)], {}
        )
    assert summary.openRiskPct == 0.0
    assert not [r for r in caplog.records if "Missing symbol spec" in r.message]


async def test_hedging_long_short_never_netted() -> None:
    long = make_position(ticket=1, side="long", price_open=2000.0, sl=1990.0)
    short = make_position(ticket=2, side="short", price_open=2000.0, sl=2010.0)
    specs = {GOLD: make_spec()}
    equity = 100_000.0
    service = make_service()

    engine_usd = open_risk_usd([long, short], specs)
    assert engine_usd == pytest.approx(200.0)  # 100 + 100, not netted to 0
    summary = await service.summarize(make_account(equity=equity), [long, short], specs)
    assert summary.openRiskPct == pytest.approx(engine_usd / equity * 100)
    assert summary.openRiskPct == pytest.approx(0.2)


async def test_daily_pnl_matches_engine_baseline_semantics() -> None:
    service = make_service(day_baseline=100_000.0)

    summary = await service.summarize(make_account(equity=99_000.0), [], {})

    assert summary.dailyPnl == pytest.approx(-1000.0)
    # Same baseline the engine's daily-loss gate reads: 1% loss, holds.
    loss_pct = (100_000.0 - 99_000.0) / 100_000.0 * 100.0
    assert loss_pct == pytest.approx(1.0)

    no_baseline = make_service(day_baseline=None)
    summary = await no_baseline.summarize(make_account(equity=99_000.0), [], {})
    assert summary.dailyPnl == 0.0


async def test_drawdown_matches_engine_gate_formula() -> None:
    service = make_service(peak_equity=100_000.0)

    summary = await service.summarize(make_account(equity=95_000.0), [], {})

    assert summary.drawdownPct == pytest.approx(5.0)

    fresh = make_service(peak_equity=0.0)
    summary = await fresh.summarize(make_account(equity=50_000.0), [], {})
    assert summary.drawdownPct == 0.0


async def test_zero_equity_yields_zero_open_risk() -> None:
    service = make_service()
    positions = [make_position(price_open=2000.0, sl=1990.0, volume=0.1)]
    specs = {GOLD: make_spec()}

    summary = await service.summarize(make_account(equity=0.0), positions, specs)

    assert summary.openRiskPct == 0.0


__all__ = ["StubConfig", "StubRuntime"]
