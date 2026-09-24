"""Tests for the forecast context-window builder (plan §5.2 / §12).

Pure logic + a fake ``OhlcReader``: no Mongo, no network, no weights, no MT5.
"""

from __future__ import annotations

import math

import pytest

from app.broker.base import Bar
from app.forecast.interface import DxyGapError, ForecastError, ShortHistoryError
from app.forecast.windows import (
    ForecastConfig,
    align_and_fill,
    build_forecast_window,
    closes_to_log_returns,
    returns_to_prices,
)

STEP = 900
T0 = 1_700_000_000


def make_bars(
    start: int, count: int, close_start: float = 2000.0, close_step: float = 0.5
) -> list[Bar]:
    """Build ``count`` oldest-first M15 bars with steadily rising closes."""
    bars: list[Bar] = []
    for i in range(count):
        close = close_start + i * close_step
        bars.append(
            Bar(
                time=start + i * STEP,
                open=close - 0.2,
                high=close + 0.3,
                low=close - 0.4,
                close=close,
                volume=7,
            )
        )
    return bars


def tiny_config(**overrides: object) -> ForecastConfig:
    base = ForecastConfig(context_bars=8, horizon_bars=4)
    if not overrides:
        return base
    kwargs: dict[str, object] = {
        "context_bars": base.context_bars,
        "horizon_bars": base.horizon_bars,
        "quantile_levels": base.quantile_levels,
        "model_id": base.model_id,
        "gold_symbol": base.gold_symbol,
        "dxy_symbol": base.dxy_symbol,
        "timeframe": base.timeframe,
        "max_dxy_fill": base.max_dxy_fill,
    }
    kwargs.update(overrides)
    return ForecastConfig(**kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Defaults + env overrides
# ---------------------------------------------------------------------------


def test_defaults_match_plan() -> None:
    config = ForecastConfig()
    assert config.context_bars == 512
    assert config.horizon_bars == 12
    assert config.quantile_levels == (0.1, 0.5, 0.9)
    assert config.model_id == "google/timesfm-3.0-pytorch"
    assert config.gold_symbol == "XAUUSD-VIP"
    assert config.dxy_symbol == "USDX."
    assert config.timeframe == "M15"
    # 24: USDX. halts daily through the rollover (routinely 8 M15 bars, but
    # 9-12 on longer closings and 13 on holiday eves) while gold trades on;
    # the budget must clear every benign closure with margin, and 24 sits in
    # the empty band below genuine multi-day halts (197+ bars).
    assert config.max_dxy_fill == 24


def test_from_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TIMESFM_CONTEXT_BARS", "64")
    monkeypatch.setenv("TIMESFM_HORIZON_BARS", "6")
    monkeypatch.setenv("TIMESFM_QUANTILES", "0.2,0.5,0.8")
    monkeypatch.setenv("TIMESFM_MODEL_ID", "google/timesfm-3.0-pytorch")
    config = ForecastConfig.from_env()
    assert config.context_bars == 64
    assert config.horizon_bars == 6
    assert config.quantile_levels == (0.2, 0.5, 0.8)


def test_from_env_bad_values_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TIMESFM_CONTEXT_BARS", "0")
    with pytest.raises(ForecastError):
        ForecastConfig.from_env()
    monkeypatch.setenv("TIMESFM_CONTEXT_BARS", "8")
    monkeypatch.setenv("TIMESFM_QUANTILES", "1.5")
    with pytest.raises(ForecastError):
        ForecastConfig.from_env()


# ---------------------------------------------------------------------------
# Alignment + gaps
# ---------------------------------------------------------------------------


def test_aligned_window_shapes_and_provenance() -> None:
    config = tiny_config()
    xau = make_bars(T0, 8)
    dxy = make_bars(T0, 8, close_start=100.0, close_step=0.01)
    window = align_and_fill(xau, dxy, config)
    assert len(window.targets) == 2
    assert len(window.targets[0]) == 8
    assert len(window.targets[1]) == 8
    assert len(window.times) == 8
    assert window.times == tuple(T0 + i * STEP for i in range(8))
    assert window.max_bar_time == T0 + 7 * STEP
    assert window.last_closes == (xau[-1].close, dxy[-1].close)
    assert window.symbol_gold == "XAUUSD-VIP"
    assert window.symbol_dxy == "USDX."
    assert window.timeframe == "M15"
    assert window.context_bars == 8
    assert window.horizon_bars == 4


def test_dxy_single_gap_forward_filled() -> None:
    config = tiny_config(max_dxy_fill=1)
    xau = make_bars(T0, 8)
    dxy = [bar for i, bar in enumerate(make_bars(T0, 8, 100.0, 0.01)) if i != 3]
    window = align_and_fill(xau, dxy, config)
    assert window.closes[1][3] == pytest.approx(dxy[2].close)


def test_dxy_two_consecutive_gaps_forward_filled() -> None:
    config = tiny_config(max_dxy_fill=2)
    xau = make_bars(T0, 8)
    full = make_bars(T0, 8, 100.0, 0.01)
    dxy = [bar for i, bar in enumerate(full) if i not in (4, 5)]
    window = align_and_fill(xau, dxy, config)
    assert window.closes[1][4] == pytest.approx(full[3].close)
    assert window.closes[1][5] == pytest.approx(full[3].close)


def test_dxy_three_consecutive_gaps_abort() -> None:
    config = tiny_config(max_dxy_fill=2)
    xau = make_bars(T0, 8)
    full = make_bars(T0, 8, 100.0, 0.01)
    dxy = [bar for i, bar in enumerate(full) if i not in (2, 3, 4)]
    with pytest.raises(DxyGapError):
        align_and_fill(xau, dxy, config)


def test_default_budget_covers_benign_dxy_closures() -> None:
    """Routine (8) and holiday-eve (13) USDX. closures forward-fill under 512."""
    config = ForecastConfig(context_bars=32, horizon_bars=4)
    full = make_bars(T0, 32, 100.0, 0.01)
    for closure in (8, 13):
        xau = make_bars(T0, 32)
        dxy = [bar for i, bar in enumerate(full) if i not in range(6, 6 + closure)]
        window = align_and_fill(xau, dxy, config)
        assert window.closes[1][6] == pytest.approx(full[5].close)
        assert window.closes[1][6 + closure - 1] == pytest.approx(full[5].close)


def test_gap_longer_than_default_budget_aborts() -> None:
    """A genuine multi-day DXY halt (25+ bars) still aborts the window."""
    config = ForecastConfig(context_bars=64, horizon_bars=4)
    xau = make_bars(T0, 64)
    full = make_bars(T0, 64, 100.0, 0.01)
    dxy = [bar for i, bar in enumerate(full) if i not in range(6, 6 + 25)]
    with pytest.raises(DxyGapError):
        align_and_fill(xau, dxy, config)


def test_dxy_leading_gap_with_prior_fills() -> None:
    config = tiny_config()
    xau = make_bars(T0, 8)
    # DXY history starts one bar earlier (fill prior) then skips the first spine bar.
    prior = make_bars(T0 - STEP, 1, close_start=99.5, close_step=0.01)
    rest = [bar for bar in make_bars(T0, 8, 100.0, 0.01) if bar.time != T0]
    window = align_and_fill(xau, [*prior, *rest], config)
    assert window.closes[1][0] == pytest.approx(99.5)


def test_dxy_leading_gap_without_prior_aborts() -> None:
    config = tiny_config()
    xau = make_bars(T0, 8)
    dxy = [bar for bar in make_bars(T0, 8, 100.0, 0.01) if bar.time != T0]
    with pytest.raises(DxyGapError):
        align_and_fill(xau, dxy, config)


def test_short_history_aborts_never_pads() -> None:
    config = tiny_config()
    xau = make_bars(T0, 7)
    dxy = make_bars(T0, 7, 100.0, 0.01)
    with pytest.raises(ShortHistoryError):
        align_and_fill(xau, dxy, config)


def test_uses_last_context_bars_of_long_history() -> None:
    config = tiny_config()
    xau = make_bars(T0, 20)
    dxy = make_bars(T0, 20, 100.0, 0.01)
    window = align_and_fill(xau, dxy, config)
    assert window.times[0] == T0 + 12 * STEP
    assert len(window.times) == 8


# ---------------------------------------------------------------------------
# Log-returns transform
# ---------------------------------------------------------------------------


def test_log_returns_known_values() -> None:
    out = closes_to_log_returns([100.0, 110.0, 121.0])
    assert out[0] == 0.0
    assert out[1] == pytest.approx(math.log(1.1))
    assert out[2] == pytest.approx(math.log(1.1))


def test_returns_roundtrip_through_prices() -> None:
    closes = [2000.0, 2005.0, 1998.0, 2010.0]
    returns = closes_to_log_returns(closes)
    rebuilt = returns_to_prices(closes[0], returns)
    assert rebuilt[0] == pytest.approx(closes[0])
    assert rebuilt[-1] == pytest.approx(closes[-1])


def test_non_positive_close_rejected() -> None:
    with pytest.raises(ForecastError):
        closes_to_log_returns([100.0, 0.0])


# ---------------------------------------------------------------------------
# Async builder over a fake reader
# ---------------------------------------------------------------------------


class FakeReader:
    """In-memory ``OhlcReader`` double (no Mongo, no MT5)."""

    def __init__(self, xau: list[Bar], dxy: list[Bar]) -> None:
        self._bars = {"XAUUSD-VIP": xau, "USDX.": dxy}
        self.calls: list[tuple[str, str, int]] = []

    async def get_latest(self, symbol: str, timeframe: str, count: int) -> list[Bar]:
        self.calls.append((symbol, timeframe, count))
        return list(self._bars[symbol][-count:])


async def test_build_forecast_window_reads_m15_only() -> None:
    config = tiny_config()
    reader = FakeReader(make_bars(T0, 8), make_bars(T0, 8, 100.0, 0.01))
    window = await build_forecast_window(reader, config)
    assert len(window.times) == 8
    assert {call[1] for call in reader.calls} == {"M15"}
    symbols = {call[0] for call in reader.calls}
    assert symbols == {"XAUUSD-VIP", "USDX."}


async def test_build_forecast_window_short_history_aborts() -> None:
    config = tiny_config()
    reader = FakeReader(make_bars(T0, 3), make_bars(T0, 3, 100.0, 0.01))
    with pytest.raises(ShortHistoryError):
        await build_forecast_window(reader, config)
