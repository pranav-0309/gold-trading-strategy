"""TimesFM 3.0 forecaster (plan §5.3). The ONLY torch-touching module.

Verified API (checked 2026-09-16 at build time):

* PyPI ``timesfm==3.0.2`` (3.0.0 released 2026-08-28; latest 3.0.2 released
  2026-09-09; ``Requires-Python >= 3.10``; ``pip install timesfm[torch]``).
* ``from timesfm3 import TimesFM3Evaluator, ModelConfig`` (top-level lazy
  re-export of the ``timesfm3.torch`` backend; the legacy
  ``timesfm3.evaluator`` path is a shim re-exporting ``timesfm3.torch.evaluator``).
* ``ModelConfig(checkpoint_path="google/timesfm-3.0-pytorch",
  per_core_batch_size=<int>, device="cpu", ...)`` — dataclass; ``device=None``
  auto-selects CUDA else CPU. ``input_patch_length`` is 32, ``output_patch_length``
  is 64, ``quantiles`` default to the 9 deciles ``[0.1 .. 0.9]`` (median index 4).
* ``TimesFM3Evaluator(config).predict_batch(contexts, horizon, ...,
  return_quantiles=True, use_symmetric_averaging=..., make_positive=...,
  sort_quantiles=...) -> Iterator[ForecastOutput]`` where each context is a
  ``np.ndarray`` of shape ``(num_variates, context)`` (2D) or ``(context,)``
  (1D). ``ForecastOutput`` is a frozen dataclass with ``ts_id``,
  ``forecast`` (``(V, H)`` median) and ``quantiles`` (``(V, H, 9)``).
* HF checkpoint ``google/timesfm-3.0-pytorch`` (330M params, TimesFM
  Non-Commercial License v1.0 for the weights; code is Apache-2.0).

Deliberate choices (deviations from evaluator defaults, with rationale):

* ``device="cpu"`` and ``per_core_batch_size=1`` for v1 (one local Windows
  machine, one joint ``(2, context)`` input per run; no concurrency benefit).
* ``use_symmetric_averaging=False`` (evaluator default ``True``): symmetric
  averaging doubles the forward passes (``+x``/``-x``) for benchmark symmetry;
  v1 wants one forward pass inside the 30–90s pipeline budget.
* ``make_positive=False`` (evaluator default ``True``): inputs are log-returns
  which are legitimately negative; clamping would corrupt direction.
* Model construction (``TimesFM3Forecaster._init_model``) already does
  ``model.eval()`` + ``model.to(device)`` internally — eval/CPU holds by
  construction, asserted in code review against the pinned source above.

Import safety: ``timesfm``/``torch`` are imported lazily inside
:meth:`TimesfmForecaster._ensure_evaluator` only. Importing this module without
the packages installed works fine; attempting real inference then returns a
failed :class:`ForecastResult` with ``error_code="timesfm-unavailable"`.
Tests inject stubbed evaluators via ``_evaluator_factory`` and never touch
weights, network, or GPU.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

from app.forecast.interface import (
    ForecastInferenceError,
    ForecastResult,
    ForecastWindow,
    TimesfmUnavailableError,
)
from app.forecast.windows import ForecastConfig, returns_to_prices

FULL_QUANTILE_LEVELS: tuple[float, ...] = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)
VERIFIED_TIMESFM_VERSION = "3.0.2"
VERIFIED_CHECKPOINT = "google/timesfm-3.0-pytorch"


def _quantile_index(level: float) -> int:
    """Map a requested quantile level onto the 9-decile index (closest match)."""
    best = 0
    best_dist = abs(FULL_QUANTILE_LEVELS[0] - level)
    for idx in range(1, len(FULL_QUANTILE_LEVELS)):
        dist = abs(FULL_QUANTILE_LEVELS[idx] - level)
        if dist < best_dist:
            best = idx
            best_dist = dist
    return best


class TimesfmForecaster:
    """``Forecaster`` backed by a lazily loaded TimesFM 3.0 evaluator."""

    def __init__(
        self,
        config: ForecastConfig | None = None,
        *,
        _evaluator_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._config = config if config is not None else ForecastConfig()
        self._evaluator_factory = _evaluator_factory
        self._evaluator: Any | None = None
        self._lock = threading.Lock()

    @property
    def config(self) -> ForecastConfig:
        """Return the window/model configuration this forecaster was built with."""
        return self._config

    def _ensure_evaluator(self) -> Any:
        """Load (once, thread-safe) and return the underlying evaluator."""
        if self._evaluator is not None:
            return self._evaluator
        with self._lock:
            if self._evaluator is not None:
                return self._evaluator
            if self._evaluator_factory is not None:
                self._evaluator = self._evaluator_factory()
                return self._evaluator
            self._evaluator = _create_evaluator(self._config)
            return self._evaluator

    def _predict_blocking(self, window: ForecastWindow) -> ForecastResult:
        """Synchronous single-forward-pass inference (runs inside a worker thread)."""
        started = time.perf_counter()
        try:
            evaluator = self._ensure_evaluator()
        except TimesfmUnavailableError as exc:
            latency = (time.perf_counter() - started) * 1000.0
            return _failure(window, TimesfmUnavailableError.error_code, latency, str(exc))
        try:
            targets = np.asarray(window.targets, dtype=np.float32)
            outputs = list(
                evaluator.predict_batch(
                    contexts=[targets],
                    horizon=window.horizon_bars,
                    return_quantiles=True,
                    use_symmetric_averaging=False,
                    make_positive=False,
                    sort_quantiles=True,
                )
            )
            if not outputs:
                raise ForecastInferenceError("evaluator returned no outputs")
            result = _to_result(window, outputs[0], self._config.model_id)
        except ForecastInferenceError as exc:
            latency = (time.perf_counter() - started) * 1000.0
            return _failure(window, ForecastInferenceError.error_code, latency, str(exc))
        except Exception as exc:  # noqa: BLE001 - every failure persists, never leaks
            latency = (time.perf_counter() - started) * 1000.0
            return _failure(window, ForecastInferenceError.error_code, latency, str(exc))
        latency = (time.perf_counter() - started) * 1000.0
        return ForecastResult(
            success=result.success,
            model_id=result.model_id,
            timeframe=result.timeframe,
            symbol_gold=result.symbol_gold,
            symbol_dxy=result.symbol_dxy,
            context_bars=result.context_bars,
            horizon_bars=result.horizon_bars,
            quantile_levels=result.quantile_levels,
            max_bar_time=result.max_bar_time,
            latency_ms=latency,
            last_closes=result.last_closes,
            point=result.point,
            quantiles=result.quantiles,
            error_code=result.error_code,
        )

    async def forecast(self, window: ForecastWindow) -> ForecastResult:
        """Run inference in a worker thread so the asyncio loop never blocks."""
        return await asyncio.to_thread(self._predict_blocking, window)


def _create_evaluator(config: ForecastConfig) -> Any:
    """Import ``timesfm3`` lazily and build the CPU evaluator (once per process)."""
    try:
        from timesfm3 import ModelConfig, TimesFM3Evaluator  # type: ignore[import-untyped]
    except Exception as exc:
        raise TimesfmUnavailableError(
            "timesfm package not installed; install timesfm[torch]>=3.0 "
            f"to enable real inference: {exc}"
        ) from exc
    try:
        model_config = ModelConfig(
            checkpoint_path=config.model_id,
            per_core_batch_size=1,
            device="cpu",
        )
        return TimesFM3Evaluator(model_config)
    except Exception as exc:
        raise ForecastInferenceError(f"failed to load TimesFM checkpoint: {exc}") from exc


def _failure(
    window: ForecastWindow, error_code: str, latency_ms: float, _detail: str
) -> ForecastResult:
    """Build a persistable failure result (point/quantiles stay ``None``)."""
    return ForecastResult(
        success=False,
        model_id=window.model_id,
        timeframe=window.timeframe,
        symbol_gold=window.symbol_gold,
        symbol_dxy=window.symbol_dxy,
        context_bars=window.context_bars,
        horizon_bars=window.horizon_bars,
        quantile_levels=window.quantile_levels,
        max_bar_time=window.max_bar_time,
        latency_ms=latency_ms,
        last_closes=window.last_closes,
        point=None,
        quantiles={},
        error_code=error_code,
    )


def _to_result(window: ForecastWindow, output: Any, model_id: str) -> ForecastResult:
    """Validate raw evaluator output and inverse-transform returns → prices."""
    horizon = window.horizon_bars
    forecast = output.forecast
    quantiles = output.quantiles
    if forecast is None or quantiles is None:
        raise ForecastInferenceError("evaluator returned None forecast/quantiles")
    point_returns = np.asarray(forecast)
    quantile_returns = np.asarray(quantiles)
    if point_returns.shape != (2, horizon):
        raise ForecastInferenceError(
            f"bad point shape {point_returns.shape}, expected (2, {horizon})"
        )
    if quantile_returns.shape != (2, horizon, len(FULL_QUANTILE_LEVELS)):
        raise ForecastInferenceError(
            f"bad quantiles shape {quantile_returns.shape}, "
            f"expected (2, {horizon}, {len(FULL_QUANTILE_LEVELS)})"
        )
    order = _ordered_levels(window.quantile_levels)
    point_prices: list[tuple[float, ...]] = []
    for variate in range(2):
        path = returns_to_prices(window.last_closes[variate], _as_floats(point_returns[variate]))
        point_prices.append(tuple(path))
    bands: dict[float, tuple[tuple[float, ...], tuple[float, ...]]] = {}
    for level in order:
        idx = _quantile_index(level)
        rows: list[tuple[float, ...]] = []
        for variate in range(2):
            path = returns_to_prices(
                window.last_closes[variate],
                _as_floats(quantile_returns[variate, :, idx]),
            )
            rows.append(tuple(path))
        bands[level] = (rows[0], rows[1])
    return ForecastResult(
        success=True,
        model_id=model_id,
        timeframe=window.timeframe,
        symbol_gold=window.symbol_gold,
        symbol_dxy=window.symbol_dxy,
        context_bars=window.context_bars,
        horizon_bars=window.horizon_bars,
        quantile_levels=tuple(order),
        max_bar_time=window.max_bar_time,
        latency_ms=0.0,
        last_closes=window.last_closes,
        point=(point_prices[0], point_prices[1]),
        quantiles=bands,
        error_code=None,
    )


def _ordered_levels(levels: Sequence[float]) -> list[float]:
    """Return requested quantile levels in ascending order."""
    return sorted(levels)


def _as_floats(values: Any) -> list[float]:
    """Coerce a 1-D numpy row to a plain float list."""
    return [float(v) for v in np.asarray(values).reshape(-1).tolist()]


_INSTANCE: TimesfmForecaster | None = None
_INSTANCE_LOCK = threading.Lock()

logger = __import__("logging").getLogger(__name__)


def _config_fingerprint(config: ForecastConfig) -> tuple[object, ...]:
    """Hashable snapshot of the knobs that change inference behaviour."""
    return (
        config.model_id,
        config.context_bars,
        config.horizon_bars,
        tuple(config.quantile_levels),
        config.gold_symbol,
        config.dxy_symbol,
        config.timeframe,
        config.max_dxy_fill,
    )


def get_singleton(config: ForecastConfig | None = None) -> TimesfmForecaster:
    """Return the process-wide lazy singleton, rebuilding on config drift (I6).

    The first call wins only while the config is stable: a later call with a
    different model/window fingerprint rebuilds with a warning log instead of
    silently ignoring the new config (which previously required a restart).
    """
    global _INSTANCE
    wanted = config if config is not None else ForecastConfig()
    if _INSTANCE is not None and _config_fingerprint(_INSTANCE.config) == _config_fingerprint(
        wanted
    ):
        return _INSTANCE
    with _INSTANCE_LOCK:
        if _INSTANCE is not None:
            if _config_fingerprint(_INSTANCE.config) == _config_fingerprint(wanted):
                return _INSTANCE
            logger.warning(
                "timesfm: config drift detected; rebuilding singleton",
                extra={
                    "old_model": _INSTANCE.config.model_id,
                    "new_model": wanted.model_id,
                },
            )
        _INSTANCE = TimesfmForecaster(wanted)
        return _INSTANCE


def reset_singleton() -> None:
    """Drop the cached singleton (tests only; production never calls this)."""
    global _INSTANCE
    with _INSTANCE_LOCK:
        _INSTANCE = None


__all__ = [
    "FULL_QUANTILE_LEVELS",
    "VERIFIED_CHECKPOINT",
    "VERIFIED_TIMESFM_VERSION",
    "TimesfmForecaster",
    "get_singleton",
    "reset_singleton",
]
