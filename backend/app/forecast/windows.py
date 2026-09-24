"""Rolling context-window builder (plan §5.2).

Reads M15 bars for XAUUSD-VIP + USDX through the existing ``OhlcRepository``
(``get_latest`` only — read-only, third consumer of one source), aligns the two
series on bar-open timestamps (inner join on the XAU spine), and packs a joint
``(2, context)`` target array for a single ``predict_batch`` call
(XAU row 0, DXY row 1). No covariates for v1.

Gap policy (explicit, tested): DXY gaps (index-CFD session quirks) are
forward-filled at most ``max_dxy_fill`` consecutive bars from the last seen
DXY close; a longer run, or a gap with no prior close, aborts the window with
:class:`~app.forecast.interface.DxyGapError`. The default budget is 24 because
``USDX.`` halts daily through the rollover (routinely 8 M15 bars, but 9–12 on
longer closings and 13 on holiday eves while gold trades through), so a
512-bar context always spans one closure: the budget must clear every benign
closure, and 24 sits in the wide, empty band between those (observed max 13)
and genuine multi-day DXY halts (197–293 bars), which still abort. The
previous budget of 8 equalled the routine closure exactly, so any longer
rollover aborted the whole forecast. Short history (< context aligned bars)
raises :class:`~app.forecast.interface.ShortHistoryError` — never zero-padded.

Input transform (documented, tested): closes → log-returns for model input,
``r[0] = 0.0`` and ``r[t] = ln(c[t] / c[t-1])`` for ``t > 0`` (length-preserving
so the model sees exactly ``context`` steps per variate). The service inverts
with ``price[h] = last_close * exp(cumsum(return_forecast)[:h])``; see
:func:`returns_to_prices`.
"""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from app.settings import Settings

from app.broker.base import Bar
from app.forecast.interface import DxyGapError, ForecastError, ForecastWindow, ShortHistoryError
from app.timeframes import Timeframe

DEFAULT_CONTEXT_BARS = 512
DEFAULT_HORIZON_BARS = 12
DEFAULT_QUANTILES: tuple[float, ...] = (0.1, 0.5, 0.9)
DEFAULT_MODEL_ID = "google/timesfm-3.0-pytorch"
DEFAULT_GOLD_SYMBOL = "XAUUSD-VIP"
DEFAULT_DXY_SYMBOL = "USDX."
DEFAULT_TIMEFRAME: Timeframe = "M15"
#: ``USDX.`` halts daily and prints no M15 bars through the 22:00–23:45 UTC
#: rollover (routinely 8 bars, but 9–12 on longer closings and 13 on holiday
#: eves) while gold trades through, so a 512-bar context always contains one
#: closure. The budget must clear every benign closure with margin, and 24
#: sits in the wide, empty band between those (observed max 13) and genuine
#: multi-day DXY halts (197–293 bars), which still abort. The older budget of
#: 8 equalled the routine closure exactly, so any longer rollover aborted the
#: whole forecast.
DEFAULT_MAX_DXY_FILL = 24
_DXY_LOOKBACK_SLACK = 8


class OhlcReader(Protocol):
    """Structural subset of ``OhlcRepository`` used here (read-only)."""

    async def get_latest(self, symbol: str, timeframe: Timeframe, count: int) -> list[Bar]:
        """Return the newest ``count`` bars, oldest first."""
        ...


@dataclass(frozen=True, slots=True)
class ForecastConfig:
    """Window + model knobs; env overrides per plan §5.2/§11."""

    context_bars: int = DEFAULT_CONTEXT_BARS
    horizon_bars: int = DEFAULT_HORIZON_BARS
    quantile_levels: tuple[float, ...] = DEFAULT_QUANTILES
    model_id: str = DEFAULT_MODEL_ID
    gold_symbol: str = DEFAULT_GOLD_SYMBOL
    dxy_symbol: str = DEFAULT_DXY_SYMBOL
    timeframe: Timeframe = DEFAULT_TIMEFRAME
    max_dxy_fill: int = DEFAULT_MAX_DXY_FILL

    @classmethod
    def from_env(cls) -> ForecastConfig:
        """Build from ``TIMESFM_*`` env vars, falling back to plan defaults."""
        context = _env_int("TIMESFM_CONTEXT_BARS", DEFAULT_CONTEXT_BARS)
        horizon = _env_int("TIMESFM_HORIZON_BARS", DEFAULT_HORIZON_BARS)
        quantiles = _env_quantiles("TIMESFM_QUANTILES", DEFAULT_QUANTILES)
        model_id = os.getenv("TIMESFM_MODEL_ID", DEFAULT_MODEL_ID)
        return cls(
            context_bars=context,
            horizon_bars=horizon,
            quantile_levels=quantiles,
            model_id=model_id,
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> ForecastConfig:
        """Build from ``Settings`` (single source of truth, I4)."""
        levels: list[float] = []
        for token in settings.timesfm_quantiles.split(","):
            token = token.strip()
            if token:
                levels.append(float(token))
        return cls(
            context_bars=settings.timesfm_context_bars,
            horizon_bars=settings.timesfm_horizon_bars,
            quantile_levels=tuple(sorted(levels)) if levels else DEFAULT_QUANTILES,
            model_id=settings.timesfm_model_id,
            gold_symbol=settings.mt5_symbol_gold,
            dxy_symbol=settings.mt5_symbol_dxy,
        )


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ForecastError(f"{name} must be an int, got {raw!r}") from exc
    if value <= 0:
        raise ForecastError(f"{name} must be positive, got {value}")
    return value


def _env_quantiles(name: str, default: tuple[float, ...]) -> tuple[float, ...]:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    levels: list[float] = []
    for token in raw.split(","):
        token = token.strip()
        if not token:
            continue
        try:
            level = float(token)
        except ValueError as exc:
            raise ForecastError(f"{name} must be comma floats, got {raw!r}") from exc
        if not 0.0 < level < 1.0:
            raise ForecastError(f"{name} levels must be in (0, 1), got {level}")
        levels.append(level)
    if not levels:
        return default
    return tuple(sorted(levels))


def closes_to_log_returns(closes: Sequence[float]) -> list[float]:
    """Map price closes to length-preserving log-returns.

    ``r[0] = 0.0``; ``r[t] = ln(c[t] / c[t-1])``. All closes must be > 0.
    """
    returns: list[float] = []
    previous: float | None = None
    for close in closes:
        if close <= 0:
            raise ForecastError(f"log-returns need positive closes, got {close}")
        if previous is None:
            returns.append(0.0)
        else:
            returns.append(math.log(close / previous))
        previous = close
    return returns


def returns_to_prices(last_close: float, returns: Sequence[float]) -> list[float]:
    """Invert :func:`closes_to_log_returns` for a forecast path.

    ``price[h] = last_close * exp(sum(returns[:h+1]))``.
    """

    if last_close <= 0:
        raise ForecastError(f"inverse transform needs a positive anchor, got {last_close}")
    prices: list[float] = []
    cumulative = 0.0
    for step in returns:
        cumulative += step
        prices.append(last_close * math.exp(cumulative))
    return prices


def align_and_fill(
    xau_bars: Sequence[Bar],
    dxy_bars: Sequence[Bar],
    config: ForecastConfig = ForecastConfig(),  # noqa: B008 - immutable default is safe
) -> ForecastWindow:
    """Pure alignment: XAU spine + bounded DXY forward-fill → :class:`ForecastWindow`.

    Both inputs are oldest-first. Only the last ``config.context_bars`` XAU bars
    form the spine; DXY bars outside the spine window only serve as fill priors.
    """
    if len(xau_bars) < config.context_bars:
        raise ShortHistoryError(
            f"short history: need {config.context_bars} XAU bars, got {len(xau_bars)}"
        )
    spine = list(xau_bars[-config.context_bars :])
    dxy_by_time = {bar.time: bar.close for bar in dxy_bars}

    closes_xau: list[float] = []
    closes_dxy: list[float] = []
    times: list[int] = []
    consecutive_fill = 0
    last_dxy_close: float | None = None
    # Prime the fill prior from DXY bars strictly older than the spine start.
    spine_start = spine[0].time
    older = [bar.close for bar in dxy_bars if bar.time < spine_start]
    if older:
        last_dxy_close = older[-1]

    for bar in spine:
        closes_xau.append(bar.close)
        times.append(bar.time)
        hit = dxy_by_time.get(bar.time)
        if hit is not None:
            closes_dxy.append(hit)
            last_dxy_close = hit
            consecutive_fill = 0
        else:
            if last_dxy_close is None or consecutive_fill >= config.max_dxy_fill:
                raise DxyGapError(
                    f"DXY gap abort at bar time {bar.time}: "
                    f"{consecutive_fill + 1} consecutive missing "
                    f"(budget {config.max_dxy_fill})"
                )
            closes_dxy.append(last_dxy_close)
            consecutive_fill += 1

    targets = (tuple(closes_to_log_returns(closes_xau)), tuple(closes_to_log_returns(closes_dxy)))
    return ForecastWindow(
        targets=targets,
        closes=(tuple(closes_xau), tuple(closes_dxy)),
        times=tuple(times),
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


async def build_forecast_window(
    repo: OhlcReader,
    config: ForecastConfig = ForecastConfig(),  # noqa: B008 - immutable default is safe
) -> ForecastWindow:
    """Read M15 bars via ``repo`` (read-only) and build the joint window."""
    xau = await repo.get_latest(config.gold_symbol, config.timeframe, config.context_bars)
    dxy = await repo.get_latest(
        config.dxy_symbol,
        config.timeframe,
        config.context_bars + config.max_dxy_fill + _DXY_LOOKBACK_SLACK,
    )
    return align_and_fill(xau, dxy, config)


__all__ = [
    "DEFAULT_CONTEXT_BARS",
    "DEFAULT_DXY_SYMBOL",
    "DEFAULT_GOLD_SYMBOL",
    "DEFAULT_HORIZON_BARS",
    "DEFAULT_MODEL_ID",
    "DEFAULT_QUANTILES",
    "DEFAULT_TIMEFRAME",
    "ForecastConfig",
    "OhlcReader",
    "align_and_fill",
    "build_forecast_window",
    "closes_to_log_returns",
    "returns_to_prices",
]
