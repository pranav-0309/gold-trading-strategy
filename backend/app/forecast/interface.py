"""Engine-agnostic forecaster interface (plan §5.1).

Every consumer (Forecast agent, ``predictions`` writer, future Phase 5 loop)
depends on the :class:`Forecaster` protocol, never on TimesFM classes. A 3.0
migration later means a new implementation of the same protocol.

Named errors: all forecast-domain failures derive from :class:`ForecastError`
so callers branch on the error *type*, mirroring ``app/broker/base.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


class ForecastError(Exception):
    """Base class for every forecast-domain failure."""

    error_code: str = "forecast-error"


class ShortHistoryError(ForecastError):
    """Fewer aligned bars than the configured context (never zero-padded)."""

    error_code: str = "short-history"


class DxyGapError(ForecastError):
    """DXY gap longer than the forward-fill budget; window aborted, not silently filled."""

    error_code: str = "dxy-gap-abort"


class ForecastInferenceError(ForecastError):
    """The model call itself failed (weights, shape, runtime)."""

    error_code: str = "inference-error"


class TimesfmUnavailableError(ForecastError):
    """The ``timesfm``/``torch`` packages are not installed in this environment."""

    error_code: str = "timesfm-unavailable"


@dataclass(frozen=True, slots=True)
class ForecastWindow:
    """Aligned bivariate model input built by :mod:`app.forecast.windows`.

    ``targets`` are log-returns (see ``windows`` docstring) with shape
    ``(2, context)``: row 0 is XAUUSD, row 1 is USDX. ``closes`` are the
    matching price closes in the same layout, used for the inverse transform.
    ``times`` are the aligned bar-open timestamps (Unix seconds), oldest first.
    """

    targets: tuple[tuple[float, ...], tuple[float, ...]]
    closes: tuple[tuple[float, ...], tuple[float, ...]]
    times: tuple[int, ...]
    symbol_gold: str
    symbol_dxy: str
    timeframe: str
    context_bars: int
    horizon_bars: int
    quantile_levels: tuple[float, ...]
    model_id: str
    max_bar_time: int
    last_closes: tuple[float, float]


@dataclass(frozen=True, slots=True)
class ForecastResult:
    """One inference outcome, success or named failure (plan §5.3).

    Success carries price-space ``point`` and ``quantiles`` with layout
    ``[variate][step]`` (variate 0 = XAU, 1 = DXY) plus full provenance.
    Failures carry ``success=False``, an ``error_code``, and ``None`` payloads
    so the repository persists them instead of leaving silent gaps.
    """

    success: bool
    model_id: str
    timeframe: str
    symbol_gold: str
    symbol_dxy: str
    context_bars: int
    horizon_bars: int
    quantile_levels: tuple[float, ...] = ()
    max_bar_time: int = 0
    latency_ms: float = 0.0
    last_closes: tuple[float, float] = (0.0, 0.0)
    point: tuple[tuple[float, ...], tuple[float, ...]] | None = None
    quantiles: dict[float, tuple[tuple[float, ...], tuple[float, ...]]] = field(
        default_factory=dict
    )
    error_code: str | None = None
    #: Additive (P1-2): terminal band widths of the model's own recent
    #: forecasts, used to turn ``uncertainty`` into a computed percentile.
    #: Empty means "no history available" → the node keeps the LLM value.
    band_width_history: tuple[float, ...] = ()


class Forecaster(Protocol):
    """Engine-agnostic forecasting capability."""

    async def forecast(self, window: ForecastWindow) -> ForecastResult:
        """Run one inference over ``window`` and return the persisted-shape result."""
        ...


__all__ = [
    "DxyGapError",
    "Forecaster",
    "ForecastError",
    "ForecastInferenceError",
    "ForecastResult",
    "ForecastWindow",
    "ShortHistoryError",
    "TimesfmUnavailableError",
]
