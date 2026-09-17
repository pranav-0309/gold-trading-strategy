"""Tests for the TimesFM service (plan §5.3 / §12).

Stubbed weights only: a fake evaluator stands in for ``TimesFM3Evaluator``.
No network, no GPU weights, no live MT5, no real checkpoints. Import safety
(no ``timesfm``/``torch`` import at module load) is asserted explicitly.
"""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from app.forecast.interface import ForecastWindow, TimesfmUnavailableError
from app.forecast.timesfm_service import TimesfmForecaster, get_singleton, reset_singleton
from app.forecast.windows import ForecastConfig

CONTEXT = 8
HORIZON = 4


def make_config(**overrides: Any) -> ForecastConfig:
    kwargs: dict[str, Any] = {
        "context_bars": CONTEXT,
        "horizon_bars": HORIZON,
        "quantile_levels": (0.1, 0.5, 0.9),
        "model_id": "google/timesfm-3.0-pytorch",
        "gold_symbol": "XAUUSD-VIP",
        "dxy_symbol": "USDX.",
        "timeframe": "M15",
        "max_dxy_fill": 2,
    }
    kwargs.update(overrides)
    return ForecastConfig(**kwargs)


def make_window(config: ForecastConfig | None = None) -> ForecastWindow:
    config = config if config is not None else make_config()
    closes_xau = tuple(2000.0 + i * 0.5 for i in range(CONTEXT))
    closes_dxy = tuple(100.0 + i * 0.01 for i in range(CONTEXT))
    times = tuple(1_700_000_000 + i * 900 for i in range(CONTEXT))
    return ForecastWindow(
        targets=(tuple([0.0] * CONTEXT), tuple([0.0] * CONTEXT)),
        closes=(closes_xau, closes_dxy),
        times=times,
        symbol_gold=config.gold_symbol,
        symbol_dxy=config.dxy_symbol,
        timeframe=config.timeframe,
        context_bars=config.context_bars,
        horizon_bars=config.horizon_bars,
        quantile_levels=config.quantile_levels,
        model_id=config.model_id,
        max_bar_time=times[-1],
        last_closes=(closes_xau[-1], closes_dxy[-1]),
    )


class StubEvaluator:
    """Fake ``TimesFM3Evaluator`` returning deterministic return-space arrays."""

    def __init__(
        self,
        *,
        point_value: float = 0.0,
        fail_with: Exception | None = None,
        bad_shape: bool = False,
    ) -> None:
        self.point_value = point_value
        self.fail_with = fail_with
        self.bad_shape = bad_shape
        self.calls = 0
        self.seen: list[dict[str, Any]] = []

    def predict_batch(self, contexts: Any, horizon: Any, **kwargs: Any) -> Any:
        self.calls += 1
        self.seen.append({"horizon": horizon, **kwargs})
        if self.fail_with is not None:
            raise self.fail_with
        if self.bad_shape:
            forecast = np.zeros((2, horizon + 1), dtype=np.float32)
            quantiles = np.zeros((2, horizon + 1, 9), dtype=np.float32)
        else:
            forecast = np.full((2, horizon), self.point_value, dtype=np.float32)
            quantiles = np.zeros((2, horizon, 9), dtype=np.float32)
            for qi in range(9):
                quantiles[:, :, qi] = (qi - 4) * 0.001
        yield SimpleNamespace(forecast=forecast, quantiles=quantiles)


def test_module_imports_without_timesfm_or_torch() -> None:
    assert "timesfm" not in sys.modules
    assert "timesfm3" not in sys.modules
    assert "torch" not in sys.modules


async def test_success_shapes_quantiles_and_provenance() -> None:
    config = make_config()
    stub = StubEvaluator()
    forecaster = TimesfmForecaster(config, _evaluator_factory=lambda: stub)
    result = await forecaster.forecast(make_window(config))
    assert result.success is True
    assert result.error_code is None
    assert result.point is not None
    assert len(result.point) == 2
    assert len(result.point[0]) == HORIZON
    assert set(result.quantiles) == {0.1, 0.5, 0.9}
    for band in result.quantiles.values():
        assert len(band) == 2
        assert len(band[0]) == HORIZON
    # Zero return-space forecast inverts to the anchor close repeated.
    assert result.point[0][0] == pytest.approx(2003.5)
    assert result.latency_ms >= 0.0
    assert result.model_id == "google/timesfm-3.0-pytorch"
    assert result.max_bar_time == 1_700_000_000 + 7 * 900
    # Single forward pass, evaluator defaults overridden per module docstring.
    assert stub.calls == 1
    assert stub.seen[0]["return_quantiles"] is True
    assert stub.seen[0]["use_symmetric_averaging"] is False
    assert stub.seen[0]["make_positive"] is False


async def test_quantile_subset_maps_to_decile_indices() -> None:
    config = make_config()
    stub = StubEvaluator()
    forecaster = TimesfmForecaster(config, _evaluator_factory=lambda: stub)
    window = make_window(config)
    result = await forecaster.forecast(window)
    # qi=0 → -0.004, qi=4 → 0.0, qi=8 → +0.004 in return space.
    low = result.quantiles[0.1][0][0]
    mid = result.quantiles[0.5][0][0]
    high = result.quantiles[0.9][0][0]
    assert low < mid < high
    assert mid == pytest.approx(window.last_closes[0])


async def test_inference_exception_becomes_named_failure() -> None:
    config = make_config()
    stub = StubEvaluator(fail_with=RuntimeError("boom"))
    forecaster = TimesfmForecaster(config, _evaluator_factory=lambda: stub)
    result = await forecaster.forecast(make_window(config))
    assert result.success is False
    assert result.error_code == "inference-error"
    assert result.point is None
    assert result.quantiles == {}


async def test_bad_output_shape_becomes_named_failure() -> None:
    config = make_config()
    stub = StubEvaluator(bad_shape=True)
    forecaster = TimesfmForecaster(config, _evaluator_factory=lambda: stub)
    result = await forecaster.forecast(make_window(config))
    assert result.success is False
    assert result.error_code == "inference-error"


async def test_missing_package_becomes_unavailable_failure() -> None:
    config = make_config()

    def _missing() -> Any:
        raise TimesfmUnavailableError("no package")

    forecaster = TimesfmForecaster(config, _evaluator_factory=_missing)
    result = await forecaster.forecast(make_window(config))
    assert result.success is False
    assert result.error_code == "timesfm-unavailable"


async def test_singleton_loads_evaluator_once() -> None:
    config = make_config()
    loads = 0

    def _factory() -> StubEvaluator:
        nonlocal loads
        loads += 1
        return StubEvaluator()

    forecaster = TimesfmForecaster(config, _evaluator_factory=_factory)
    await forecaster.forecast(make_window(config))
    await forecaster.forecast(make_window(config))
    assert loads == 1


async def test_forecast_runs_in_worker_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    config = make_config()
    stub = StubEvaluator()
    forecaster = TimesfmForecaster(config, _evaluator_factory=lambda: stub)
    calls: list[str] = []
    real_to_thread = asyncio.to_thread

    async def _spy(func: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(getattr(func, "__name__", str(func)))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", _spy)
    result = await forecaster.forecast(make_window(config))
    assert result.success is True
    assert calls == ["_predict_blocking"]


def test_get_singleton_returns_process_wide_instance() -> None:
    reset_singleton()
    try:
        first = get_singleton(make_config())
        second = get_singleton(make_config())
        assert first is second
    finally:
        reset_singleton()
