"""TimesFM forecasting package (Phase 4, forecast scope).

Public surface: the engine-agnostic :class:`~app.forecast.interface.Forecaster`
protocol, the context-window builder in :mod:`app.forecast.windows`, the
torch-isolated :mod:`app.forecast.timesfm_service`, and the
:mod:`app.forecast.repository` persistence helper.

Hard rule (plan §4): only ``timesfm_service.py`` may import ``timesfm`` or
``torch``. Everything else codes against :mod:`app.forecast.interface`.
"""

from app.forecast.interface import (
    DxyGapError,
    Forecaster,
    ForecastError,
    ForecastInferenceError,
    ForecastResult,
    ForecastWindow,
    ShortHistoryError,
    TimesfmUnavailableError,
)
from app.forecast.repository import ForecastRepository
from app.forecast.timesfm_service import TimesfmForecaster, reset_singleton
from app.forecast.windows import ForecastConfig, align_and_fill, build_forecast_window

__all__ = [
    "DxyGapError",
    "Forecaster",
    "ForecastConfig",
    "ForecastError",
    "ForecastInferenceError",
    "ForecastRepository",
    "ForecastResult",
    "ForecastWindow",
    "ShortHistoryError",
    "TimesfmForecaster",
    "TimesfmUnavailableError",
    "align_and_fill",
    "build_forecast_window",
    "reset_singleton",
]
