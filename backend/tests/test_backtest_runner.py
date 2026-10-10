"""Runner lifecycle tests (plan §12 runner row, §13 step 9).

Against the throwaway test DB (shared ``test_db`` fixture): happy path on
scripted bars, failure → failed + error, cancel → cancelled, concurrent
start → ``ConcurrencyBusy``, provenance recorded. Scripted series reuse the
parity-test shapes (rising H4 for long bias, H1 sawtooth for level touch, a
bullish-rejection M15 trigger) so at least one setup fires deterministically.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from app.backtest.costs import DEFAULT_SPREAD_USD, CostConfig
from app.backtest.repository import BacktestRunRepository
from app.backtest.runner import (
    BacktestNotFoundError,
    BacktestParams,
    BacktestRunner,
    BacktestStateError,
    BacktestValidationError,
    BlockedWindowInput,
    ConcurrencyBusy,
)
from app.broker.base import Bar
from app.db.client import MongoDatabase
from app.db.repositories import OhlcRepository
from app.forecast.interface import ForecastResult

GOLD = "XAUUSD-VIP"
WED_START = int(datetime(2026, 9, 16, 12, 0, tzinfo=UTC).timestamp())

STAT_KEYS = {
    "sharpe",
    "sortino",
    "maxDrawdownPct",
    "winRate",
    "payoffRatio",
    "totalTrades",
    "netPnl",
    "profitFactor",
}

RISK_INPUT_KEYS = {
    "equityAtEntry",
    "atr",
    "slDistance",
    "lots",
    "kellyFraction",
    "kellyPctApplied",
}


def _bar(t: int, o: float, h: float, lo: float, c: float) -> Bar:
    return Bar(time=t, open=o, high=h, low=lo, close=c, volume=1)


def _h4_long(end: int) -> list[Bar]:
    bars: list[Bar] = []
    prev = 1998.0
    for i in range(60):
        c = 2000.0 + i * 2.0
        bars.append(_bar(end - (59 - i) * 14400, prev, max(prev, c) + 1.5, min(prev, c) - 1.5, c))
        prev = c
    return bars


def _h1_span(end: int) -> list[Bar]:
    bars: list[Bar] = []
    prev = 1995.0
    for i in range(65):
        frac = abs(((i % 20) - 10) / 10)
        c = 1995.0 + 10.0 * frac
        bars.append(_bar(end - (64 - i) * 3600, prev, max(prev, c) + 1.0, min(prev, c) - 1.0, c))
        prev = c
    return bars


def _m15_alt(start: int, n: int, base: float = 2000.0) -> list[Bar]:
    bars: list[Bar] = []
    prev = base
    for i in range(n):
        c = prev + (1.0 if i % 2 == 0 else -1.0)
        bars.append(_bar(start + i * 900, prev, max(prev, c) + 1.0, min(prev, c) - 1.0, c))
        prev = c
    return bars


def _trigger_long(t: int, prev_close: float = 2000.0) -> Bar:
    return _bar(t, prev_close - 0.2, prev_close + 1.0, prev_close - 2.0, prev_close + 0.2)


def _rally(t: int, prev: float) -> Bar:
    """Up-drift bar with no rejection wick (post-trigger silence)."""
    return _bar(t, prev, prev + 1.5, prev - 0.3, prev + 1.2)


def _m15_with_trade(start: int, n_alt: int = 20, n_rally: int = 12) -> list[Bar]:
    bars = _m15_alt(start, n_alt)
    prev = bars[-1].close
    trigger = _trigger_long(start + n_alt * 900, prev)
    bars.append(trigger)
    prev = trigger.close
    for i in range(n_alt + 1, n_alt + 1 + n_rally):
        bar = _rally(start + i * 900, prev)
        bars.append(bar)
        prev = bar.close
    return bars


def _params(**overrides: Any) -> BacktestParams:
    base: dict[str, Any] = {
        "riskPct": 1.0,
        "kellyFraction": 0.25,
        "sessionWindows": ["london", "newyork"],
        "biasTimeframe": "H4",
        "entryTimeframe": "M15",
        "trailingStop": False,
        "dateFrom": "2026-09-01",
        "dateTo": "2026-09-17",
        "atrPeriod": 14,
    }
    base.update(overrides)
    return BacktestParams(**base)


async def _seed(
    test_db: MongoDatabase,
    m15: list[Bar],
    h1: list[Bar] | None = None,
    h4: list[Bar] | None = None,
) -> None:
    repo = OhlcRepository(test_db)
    await repo.upsert_bars(GOLD, "M15", m15)
    if h1 is not None:
        await repo.upsert_bars(GOLD, "H1", h1)
    if h4 is not None:
        await repo.upsert_bars(GOLD, "H4", h4)


async def _seed_trio(test_db: MongoDatabase, m15: list[Bar]) -> tuple[list[Bar], list[Bar]]:
    """Seed M15 plus H1/H4 context ending at the last M15 bar.

    The runner loads each timeframe strictly inside [dateFrom, dateTo], so
    the context series must overlap the window with enough bars for the
    detector (51 H4, 1 H1) at every M15 bar — ending them at the M15 end
    guarantees that.
    """
    h1, h4 = _h1_span(m15[-1].time), _h4_long(m15[-1].time)
    await _seed(test_db, m15, h1, h4)
    return h1, h4


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


async def test_happy_path_complete_with_trades_and_provenance(test_db: MongoDatabase) -> None:
    m15 = _m15_with_trade(WED_START)
    h1, h4 = await _seed_trio(test_db, m15)

    runner = BacktestRunner(test_db)
    run_id = await runner.start(_params(), risk_overrides={"maxPositionPct": 1000.0})
    assert len(run_id) == 32  # hex UUID string per the contract id

    run = await runner.wait_for(run_id, timeout_s=120.0)
    assert run["status"] == "complete"
    assert run["progress"] == 1.0
    assert run["finishedAt"] is not None and run["finishedAt"] >= run["startedAt"]
    assert run["params"]["riskPct"] == 1.0
    assert run.get("error") is None

    assert set(run["stats"]) == STAT_KEYS
    assert run["stats"]["totalTrades"] >= 1
    assert run["stats"]["netPnl"] > 0  # scripted rally hits TP after costs

    for key in ("equityCurve", "drawdownCurve"):
        curve = run[key]
        assert 0 < len(curve) <= 2000
        assert curve[0]["t"] == m15[0].time
        assert curve[-1]["t"] == m15[-1].time
        assert set(curve[0]) == {"t", "equity", "drawdownPct"}

    trade = run["trades"][0]
    assert trade["direction"] == "long"
    assert trade["lots"] > 0
    assert trade["exit"] > trade["entry"]
    assert trade["outcome"] == "win"
    assert trade["session"] in ("asian", "london", "newyork", "rollover")
    assert trade["mfe"] >= 0 and trade["mae"] >= 0
    assert "agentRunId" not in trade
    assert set(trade["riskInputs"]) == RISK_INPUT_KEYS
    assert trade["riskInputs"]["equityAtEntry"] == 100_000.0
    assert trade["riskInputs"]["atr"] > 0
    assert trade["riskInputs"]["slDistance"] > 0
    assert trade["riskInputs"]["lots"] == trade["lots"]
    assert trade["riskInputs"]["kellyFraction"] == 0.25

    stored = await BacktestRunRepository(test_db).get(run_id)
    assert stored is not None
    provenance = stored.provenance
    assert provenance["symbol"] == GOLD
    assert provenance["timeframes"]["M15"]["count"] == len(m15)
    assert provenance["timeframes"]["H1"]["count"] == len(h1)
    assert provenance["timeframes"]["H4"]["count"] == len(h4)
    assert provenance["timeframes"]["M15"]["maxTime"] == m15[-1].time
    assert provenance["historyFrom"] == min(m15[0].time, h1[0].time, h4[0].time)
    assert provenance["historyTo"] == m15[-1].time
    assert stored.strategyParams["atrPeriod"] == 14


# ---------------------------------------------------------------------------
# P2-1 method plumbing: default, provenance stamp, rejection, detector parity
# ---------------------------------------------------------------------------


def test_backtest_params_method_defaults_to_detector_only() -> None:
    assert _params().method == "detector_only"
    assert _params(method="multi_agent").method == "multi_agent"


async def test_run_doc_and_provenance_carry_default_method(test_db: MongoDatabase) -> None:
    m15 = _m15_with_trade(WED_START)
    await _seed_trio(test_db, m15)
    runner = BacktestRunner(test_db)
    run_id = await runner.start(_params(), risk_overrides={"maxPositionPct": 1000.0})
    run = await runner.wait_for(run_id, timeout_s=120.0)
    assert run["status"] == "complete"
    assert run["params"]["method"] == "detector_only"
    stored = await BacktestRunRepository(test_db).get(run_id)
    assert stored is not None
    assert stored.provenance["method"] == "detector_only"


async def test_forecaster_only_without_stream_is_rejected_clearly(
    test_db: MongoDatabase,
) -> None:
    """Method B has no engine branch without a forecast stream (honest error)."""
    m15 = _m15_with_trade(WED_START)
    await _seed_trio(test_db, m15)
    runner = BacktestRunner(test_db)
    with pytest.raises(BacktestValidationError, match="forecast stream"):
        await runner.start(_params(method="forecaster_only"))
    # No run was persisted for the rejected attempt.
    assert await BacktestRunRepository(test_db).list_recent() == []


def test_unknown_method_value_is_rejected() -> None:
    """Unknown values are refused loudly (BacktestParams is still a Literal)."""
    with pytest.raises(ValidationError):
        _params(method="no-such-method")


async def test_detector_only_matches_default_trade_count_on_same_fixture(
    test_db: MongoDatabase,
) -> None:
    """Parity assertion: detector_only is exactly the current engine."""
    m15 = _m15_with_trade(WED_START)
    await _seed_trio(test_db, m15)
    runner = BacktestRunner(test_db)

    default_id = await runner.start(_params(), risk_overrides={"maxPositionPct": 1000.0})
    default_run = await runner.wait_for(default_id, timeout_s=120.0)
    detector_id = await runner.start(
        _params(method="detector_only"), risk_overrides={"maxPositionPct": 1000.0}
    )
    detector_run = await runner.wait_for(detector_id, timeout_s=120.0)

    assert default_run["status"] == "complete"
    assert detector_run["status"] == "complete"
    assert default_run["stats"]["totalTrades"] == detector_run["stats"]["totalTrades"]
    assert default_run["stats"]["totalTrades"] >= 1
    stored = await BacktestRunRepository(test_db).get(detector_id)
    assert stored is not None
    assert stored.provenance["method"] == "detector_only"
    assert stored.params["method"] == "detector_only"
    assert stored.costs["spreadUsd"] == DEFAULT_SPREAD_USD
    assert stored.blockedWindows == []


# ---------------------------------------------------------------------------
# P2-2 backtest branches: fixed_fusion proxies + forecaster_only stream
# ---------------------------------------------------------------------------


def _forecast_result(anchor: int, point_last: float, last_close: float) -> ForecastResult:
    """Successful ForecastResult anchored at ``anchor`` (epoch seconds)."""
    point = (last_close, point_last)
    return ForecastResult(
        success=True,
        model_id="timesfm-stub",
        timeframe="M15",
        symbol_gold=GOLD,
        symbol_dxy="USDX.",
        context_bars=32,
        horizon_bars=2,
        quantile_levels=(0.1, 0.5, 0.9),
        max_bar_time=anchor,
        last_closes=(last_close, 100.0),
        point=(point, (100.0, 100.0)),
    )


async def test_fixed_fusion_runs_with_proxies_and_is_deterministic(
    test_db: MongoDatabase,
) -> None:
    """No forecast stream → forecast proxy neutral; the run is byte-identical twice."""
    m15 = _m15_with_trade(WED_START)
    await _seed_trio(test_db, m15)
    runner = BacktestRunner(test_db)

    first_id = await runner.start(
        _params(method="fixed_fusion"), risk_overrides={"maxPositionPct": 1000.0}
    )
    first = await runner.wait_for(first_id, timeout_s=120.0)
    second_id = await runner.start(
        _params(method="fixed_fusion"), risk_overrides={"maxPositionPct": 1000.0}
    )
    second = await runner.wait_for(second_id, timeout_s=120.0)

    assert first["status"] == "complete" and second["status"] == "complete"
    assert first["stats"]["totalTrades"] == second["stats"]["totalTrades"]
    assert first["stats"]["netPnl"] == pytest.approx(second["stats"]["netPnl"])
    # Same book twice: compare every trade field except the random uuid ``id``.
    def _strip(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{k: v for k, v in trade.items() if k != "id"} for trade in trades]

    assert _strip(first["trades"]) == _strip(second["trades"])
    # Neutral forecast never contradicts, so the proxy run equals the detector
    # baseline (consensus holds by construction with the bias proxy).
    assert first["stats"]["totalTrades"] >= 1
    stored = await BacktestRunRepository(test_db).get(first_id)
    assert stored is not None
    assert stored.provenance["method"] == "fixed_fusion"
    assert stored.provenance["decision_core"] == "fixed_fusion"
    assert stored.provenance["fusion_proxies"]["forecast"] == "none"


async def test_fixed_fusion_forecast_contradiction_vetoes_trades(
    test_db: MongoDatabase,
) -> None:
    """A short forecast stream vetoes the long setup for the whole run."""
    m15 = _m15_with_trade(WED_START)
    await _seed_trio(test_db, m15)
    runner = BacktestRunner(test_db)

    # Anchor at the first evaluated bar with a bearish terminal path: every
    # later bar's proxy is "short", contradicting the long detector setup.
    stream = [_forecast_result(m15[0].time, point_last=m15[0].close - 5.0, last_close=m15[0].close)]
    run_id = await runner.start(
        _params(method="fixed_fusion"),
        risk_overrides={"maxPositionPct": 1000.0},
        forecast_stream=stream,
    )
    run = await runner.wait_for(run_id, timeout_s=120.0)
    assert run["status"] == "complete"
    assert run["stats"]["totalTrades"] == 0
    stored = await BacktestRunRepository(test_db).get(run_id)
    assert stored is not None
    assert stored.provenance["fusion_proxies"]["forecast"] == "stream"


async def test_forecaster_only_with_stream_produces_results(
    test_db: MongoDatabase,
) -> None:
    """A long, threshold-clearing stream lets the forecaster_only run trade."""
    m15 = _m15_with_trade(WED_START)
    await _seed_trio(test_db, m15)
    runner = BacktestRunner(test_db)

    # A ~0.25% up move from the first bar clears the 0.075% threshold and
    # matches the long setup, so the run should trade like the detector path.
    stream = [
        _forecast_result(
            m15[0].time, point_last=m15[0].close * 1.0025, last_close=m15[0].close
        )
    ]
    run_id = await runner.start(
        _params(method="forecaster_only"),
        risk_overrides={"maxPositionPct": 1000.0},
        forecast_stream=stream,
    )
    run = await runner.wait_for(run_id, timeout_s=120.0)
    assert run["status"] == "complete"
    assert run["stats"]["totalTrades"] >= 1
    stored = await BacktestRunRepository(test_db).get(run_id)
    assert stored is not None
    assert stored.provenance["method"] == "forecaster_only"


async def test_forecaster_only_stream_below_threshold_trades_nothing(
    test_db: MongoDatabase,
) -> None:
    """A sub-threshold stream (0.01%) yields no trades under method B."""
    m15 = _m15_with_trade(WED_START)
    await _seed_trio(test_db, m15)
    runner = BacktestRunner(test_db)

    stream = [
        _forecast_result(
            m15[0].time, point_last=m15[0].close * 1.0001, last_close=m15[0].close
        )
    ]
    run_id = await runner.start(
        _params(method="forecaster_only"),
        risk_overrides={"maxPositionPct": 1000.0},
        forecast_stream=stream,
    )
    run = await runner.wait_for(run_id, timeout_s=120.0)
    assert run["status"] == "complete"
    assert run["stats"]["totalTrades"] == 0



async def test_long_curves_downsampled_to_2000_with_endpoints(test_db: MongoDatabase) -> None:
    m15 = _m15_alt(WED_START, 2200)  # silence: no rejection, no setups
    _, _ = await _seed_trio(test_db, m15)

    runner = BacktestRunner(test_db)
    run_id = await runner.start(_params(dateTo="2026-10-10"))
    run = await runner.wait_for(run_id, timeout_s=180.0)

    assert run["status"] == "complete"
    assert run["stats"]["totalTrades"] == 0
    for key in ("equityCurve", "drawdownCurve"):
        curve = run[key]
        assert len(curve) == 2000
        assert curve[0]["t"] == m15[0].time
        assert curve[-1]["t"] == m15[-1].time


async def test_inputs_persisted_sidecar_costs_and_windows(test_db: MongoDatabase) -> None:
    m15 = _m15_with_trade(WED_START)
    _, _ = await _seed_trio(test_db, m15)

    runner = BacktestRunner(test_db)
    windows = [
        BlockedWindowInput(
            start=datetime(2026, 9, 17, 12, 30, tzinfo=UTC),
            end=datetime(2026, 9, 17, 13, 30, tzinfo=UTC),
            reason="NFP",
        )
    ]
    run_id = await runner.start(
        _params(),
        costs=CostConfig(spread_usd=0.5, slippage_usd_per_side=0.2),
        blocked_windows=windows,
        risk_overrides={"maxPositionPct": 1000.0},
    )
    run = await runner.wait_for(run_id, timeout_s=120.0)
    assert run["status"] == "complete"

    stored = await BacktestRunRepository(test_db).get(run_id)
    assert stored is not None
    assert stored.costs == {
        "spreadUsd": 0.5,
        "slippageUsdPerSide": 0.2,
        "commissionUsdPerSide": 0.0,
    }
    assert stored.blockedWindows == [
        {
            "start": "2026-09-17T12:30:00+00:00",
            "end": "2026-09-17T13:30:00+00:00",
            "reason": "NFP",
        }
    ]
    assert stored.strategyParams["atrPeriod"] == 14
    assert stored.params["sessionWindows"] == ["london", "newyork"]


# ---------------------------------------------------------------------------
# Failure / cancel / concurrency
# ---------------------------------------------------------------------------


async def test_no_bars_fails_with_error(test_db: MongoDatabase) -> None:
    runner = BacktestRunner(test_db)
    run_id = await runner.start(_params())  # nothing seeded
    run = await runner.wait_for(run_id, timeout_s=60.0)

    assert run["status"] == "failed"
    assert run["error"]["code"] == "NO_BARS"
    assert run["error"]["message"]
    assert run["finishedAt"] is not None
    assert run["stats"] is None
    assert run["trades"] is None


async def test_missing_h1_h4_fails_with_insufficient_history(test_db: MongoDatabase) -> None:
    await _seed(test_db, _m15_with_trade(WED_START))  # M15 only
    runner = BacktestRunner(test_db)
    run_id = await runner.start(_params())
    run = await runner.wait_for(run_id, timeout_s=60.0)

    assert run["status"] == "failed"
    assert run["error"]["code"] == "INSUFFICIENT_HISTORY"


async def test_cancel_running_run_keeps_partial_progress(test_db: MongoDatabase) -> None:
    m15 = _m15_alt(WED_START, 600)
    # Context ends at the M15 start (not the end): whatever bar the cancel
    # lands on, the prefix re-run still has H1/H4 coverage for partials.
    await _seed(test_db, m15, _h1_span(WED_START), _h4_long(WED_START))

    runner = BacktestRunner(test_db)
    run_id = await runner.start(_params(dateTo="2026-09-25"), bar_delay_s=0.005)
    for _ in range(200):  # wait until the worker is consuming bars
        if (await runner.get(run_id))["status"] == "running":
            break
        await asyncio.sleep(0.05)
    assert (await runner.get(run_id))["status"] == "running"

    await runner.cancel(run_id)
    run = await runner.wait_for(run_id, timeout_s=60.0)
    assert run["status"] == "cancelled"
    assert 0 < run["progress"] < 1.0
    assert run["finishedAt"] is not None
    assert len(run["equityCurve"]) > 0
    assert len(run["equityCurve"]) <= 2000

    with pytest.raises(BacktestStateError):
        await runner.cancel(run_id)  # terminal runs are immutable


async def test_immediate_cancel_still_settles_cancelled(test_db: MongoDatabase) -> None:
    await _seed_trio(test_db, _m15_with_trade(WED_START))
    runner = BacktestRunner(test_db)
    run_id = await runner.start(_params())
    await runner.cancel(run_id)  # queued or running — outcome is what matters
    run = await runner.wait_for(run_id, timeout_s=60.0)
    assert run["status"] == "cancelled"


async def test_second_start_while_running_raises_busy(test_db: MongoDatabase) -> None:
    m15 = _m15_alt(WED_START, 300)
    _, _ = await _seed_trio(test_db, m15)

    runner = BacktestRunner(test_db)
    first = await runner.start(_params(dateTo="2026-09-20"), bar_delay_s=0.01)
    try:
        with pytest.raises(ConcurrencyBusy):
            await runner.start(_params())
    finally:
        await runner.cancel(first)
        final = await runner.wait_for(first, timeout_s=60.0)
        assert final["status"] == "cancelled"


async def test_cancel_terminal_run_raises(test_db: MongoDatabase) -> None:
    await _seed_trio(test_db, _m15_with_trade(WED_START))
    runner = BacktestRunner(test_db)
    run_id = await runner.start(_params(), risk_overrides={"maxPositionPct": 1000.0})
    run = await runner.wait_for(run_id, timeout_s=120.0)
    assert run["status"] == "complete"
    with pytest.raises(BacktestStateError):
        await runner.cancel(run_id)


# ---------------------------------------------------------------------------
# Accessors + validation
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Auto-backfill integration
# ---------------------------------------------------------------------------


class _FakeRangeBroker:
    """Minimal ``RangeBroker``: serves prebuilt series filtered to the range."""

    def __init__(self, series: dict[str, list[Bar]]) -> None:
        self._series = series

    async def rates_in_range(
        self,
        timeframe: str,
        utc_from_s: int,
        utc_to_s: int,
        symbol: str | None = None,
    ) -> list[Bar]:
        return [b for b in self._series[timeframe] if utc_from_s <= b.time <= utc_to_s]


async def test_backfill_integration_empty_db_completes_with_trades(
    test_db: MongoDatabase,
) -> None:
    """An empty store + fake broker backfills, then runs with trades.

    Nothing is seeded: ``ensure_coverage`` must pull the H4/H1/M15 trio from
    the broker into ``ticks_ohlc`` so the run completes exactly like the
    happy path, with the backfill report in provenance.
    """
    m15 = _m15_with_trade(WED_START)
    series = {"M15": m15, "H1": _h1_span(m15[-1].time), "H4": _h4_long(m15[-1].time)}
    runner = BacktestRunner(test_db, broker=_FakeRangeBroker(series))
    run_id = await runner.start(_params(), risk_overrides={"maxPositionPct": 1000.0})
    run = await runner.wait_for(run_id, timeout_s=120.0)

    assert run["status"] == "complete"
    assert run["stats"]["totalTrades"] >= 1
    backfill = run["provenance"]["backfill"]
    assert backfill["truncated"] is False
    assert backfill["errors"] == []
    assert backfill["perTf"]["M15"]["fetched"] == len(m15)
    assert backfill["perTf"]["H4"]["fetched"] >= 51
    assert run["provenance"]["fetchFrom"]["M15"] < m15[0].time


async def test_auto_backfill_disabled_empty_db_still_no_bars(
    test_db: MongoDatabase,
) -> None:
    """``autoBackfill=False`` skips the coverage pass (no report, old outcome)."""
    runner = BacktestRunner(test_db)
    run_id = await runner.start(_params(autoBackfill=False))
    run = await runner.wait_for(run_id, timeout_s=60.0)

    assert run["status"] == "failed"
    assert run["error"]["code"] == "NO_BARS"
    assert run["provenance"]["backfill"] is None


async def test_get_unknown_raises_not_found_and_list_empty(test_db: MongoDatabase) -> None:
    runner = BacktestRunner(test_db)
    with pytest.raises(BacktestNotFoundError):
        await runner.get("deadbeef" * 4)
    with pytest.raises(BacktestNotFoundError):
        await runner.cancel("deadbeef" * 4)
    assert await runner.list_runs() == []


async def test_list_runs_summaries_newest_first(test_db: MongoDatabase) -> None:
    m15 = _m15_with_trade(WED_START)
    _, _ = await _seed_trio(test_db, m15)
    runner = BacktestRunner(test_db)

    first = await runner.start(_params(), risk_overrides={"maxPositionPct": 1000.0})
    assert (await runner.wait_for(first, timeout_s=120.0))["status"] == "complete"
    second = await runner.start(_params(), risk_overrides={"maxPositionPct": 1000.0})
    assert (await runner.wait_for(second, timeout_s=120.0))["status"] == "complete"

    history = await runner.list_runs()
    assert {row["id"] for row in history} == {first, second}
    for row in history:
        assert "equityCurve" not in row and "drawdownCurve" not in row and "trades" not in row
        assert set(row["stats"]) == STAT_KEYS
        assert row["params"]["entryTimeframe"] == "M15"
    started = [row["startedAt"] for row in history]
    assert started == sorted(started, reverse=True)


async def test_start_validation_errors(test_db: MongoDatabase) -> None:
    runner = BacktestRunner(test_db)
    with pytest.raises(BacktestValidationError):
        await runner.start(_params(dateFrom="2026-09-18", dateTo="2026-09-17"))
    with pytest.raises(BacktestValidationError):
        await runner.start(_params(dateFrom="not-a-date"))
    with pytest.raises(BacktestValidationError):
        await runner.start(_params(), equity=0.0)
    with pytest.raises(BacktestValidationError):
        await runner.start(
            _params(),
            blocked_windows=[
                BlockedWindowInput(
                    start=datetime(2026, 9, 17, 14, 0, tzinfo=UTC),
                    end=datetime(2026, 9, 17, 13, 0, tzinfo=UTC),
                    reason="inverted",
                )
            ],
        )
    with pytest.raises(ValidationError):
        _params(sessionWindows=[])
    with pytest.raises(ValidationError):
        _params(biasTimeframe="D1")
    # Only H4-bias + M15-entry is supported; anything else is a 422, never a
    # silent reinterpretation (plan §3).
    with pytest.raises(BacktestValidationError):
        await runner.start(_params(biasTimeframe="H1"))
    with pytest.raises(BacktestValidationError):
        await runner.start(_params(biasTimeframe="M15"))
    with pytest.raises(BacktestValidationError):
        await runner.start(_params(entryTimeframe="M5"))
    with pytest.raises(BacktestValidationError):
        await runner.start(_params(entryTimeframe="H1"))
