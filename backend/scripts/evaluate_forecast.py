"""TimesFM forecast calibration harness (P1-1; read-only, deterministic).

Replaces the "the forecaster was right 4/4" anecdote with measured numbers:
direction hit-rate, quantile coverage, terminal band vs realized move, and a
follow-the-point-path execution simulation with a move-threshold sweep. This is
the evidence gate for whether "Method B — forecaster-only" deserves to exist.

What it reads
-------------
* ``predictions`` (stored ``success == True`` docs written by
  :class:`app.forecast.repository.ForecastRepository`). ``timestamp`` is the
  anchor **bar-open time in seconds** (== ``maxBarTime``); ``lastCloses[0]`` is
  the anchor close; ``forecast[0]``/``quantiles[level][0]`` are XAUUSD price
  paths of ``horizonBars`` steps, so forecast step ``h`` (0-based) pairs with
  the realized bar at ``anchor + (h + 1) * 900`` seconds.
* ``ticks_ohlc`` M15 bars for join + ATR. Never written to.

Metrics (per horizon bar, terminal 12-bar/3h, and 6h)
-----------------------------------------------------
1. Direction hit-rate — point-path sign vs realized sign (flat forecasts
   bucketed separately), plus a Wilson 95% CI on the 12-bar rate.
2. Quantile coverage — P(realized in [q0.1, q0.9]) target 0.80 and
   P(realized <= q0.5) target 0.50, pooled across horizon bars.
3. Terminal band width vs realized absolute move (medians + ratio).
4. Execution simulation — enter at the anchor close, direction = point-path
   terminal sign, SL = ATR14 × 1.5, TP = SL × 2.0, round-trip costs from
   :class:`app.backtest.costs.CostConfig` defaults. Reports trades, win-rate,
   net P&L per 0.01 lot, expectancy, and expectancy vs a move-pct threshold
   sweep so the operator can pick Method B's cutoff.

Pre-registered verdict rule (printed, not tuned): Method B is supported only
when the 12-bar direction hit-rate is *clearly* above 50 % (Wilson 95 % CI lower
bound > 0.50) **and** expectancy at the best threshold is positive after costs.

Run from ``backend/``::

    uv run python scripts/evaluate_forecast.py
    uv run python scripts/evaluate_forecast.py --json-out calibration.json
    uv run python scripts/evaluate_forecast.py --extend 30   # slow: runs TimesFM

``--extend`` is off by default: it walks rolling historical M15 windows through
the real checkpoint (tens of seconds per window) and is robust to a missing
checkpoint (warn and continue).
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import sys
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.backtest.costs import (
    GOLD_CONTRACT_SIZE,
    CostConfig,
    entry_fill_price,
    exit_fill_price,
)
from app.broker.base import Bar
from app.db.client import close_db, connect_db, get_database
from app.db.collections import PREDICTIONS
from app.db.repositories import OhlcRepository
from app.forecast.interface import ForecastError
from app.forecast.timesfm_service import TimesfmForecaster
from app.forecast.windows import ForecastConfig, align_and_fill
from app.settings import get_settings
from app.strategy.indicators import atr

# --- Fixed harness knobs (documented assumptions; see module docstring) ------
BAR_SECONDS = 900
HORIZON_6H_BARS = 24
DEFAULT_HORIZON = 12
ATR_PERIOD = 14
ATR_SL_MULTIPLIER = 1.5
RISK_REWARD = 2.0
TRADE_LOTS = 0.01
ATR_LOOKBACK_BARS = 60
MIN_USABLE_PREDICTIONS = 5
EXTEND_STRIDE_BARS = 24
#: Threshold sweep: 0.00 -> 0.50 % in 0.025 steps (inclusive).
THRESHOLD_GRID: tuple[float, ...] = tuple(round(i * 0.025, 3) for i in range(21))
DXY_SPINE_SLACK = 8
WILSON_Z = 1.96


@dataclass(frozen=True, slots=True)
class ForecastRecord:
    """One forecast + its realized future bars, ready for metric evaluation."""

    source: str
    anchor_time: int
    last_close: float
    point: tuple[float, ...]
    q10: tuple[float, ...]
    q50: tuple[float, ...]
    q90: tuple[float, ...]
    bars_after: tuple[Bar | None, ...]
    atr_at_anchor: float | None

    def realized(self, h: int) -> float | None:
        """Realized close at horizon step ``h`` (1-based), or ``None`` on a gap."""
        if h < 1 or h > len(self.bars_after):
            return None
        bar = self.bars_after[h - 1]
        return bar.close if bar is not None else None


@dataclass(frozen=True, slots=True)
class Trade:
    """One simulated follow-the-point-path trade."""

    direction: str
    exit_reason: str
    pnl_usd: float
    move_pct_abs: float


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--extend",
        type=int,
        default=0,
        help="Rolling historical windows to forecast with TimesFM (default: 0 = off; slow).",
    )
    parser.add_argument(
        "--json-out",
        default=None,
        help="Also write the JSON summary to this path (always printed to stdout).",
    )
    parser.add_argument(
        "--horizon",
        type=int,
        default=DEFAULT_HORIZON,
        help=f"Evaluation horizon in M15 bars (default: {DEFAULT_HORIZON}).",
    )
    return parser.parse_args()


# --- small pure helpers -------------------------------------------------------


def _sign(value: float) -> int:
    if value > 0:
        return 1
    if value < 0:
        return -1
    return 0


def _median(values: Sequence[float]) -> float | None:
    return float(statistics.median(values)) if values else None


def _wilson_interval(successes: int, n: int, z: float = WILSON_Z) -> tuple[float, float] | None:
    """Wilson score 95 % CI for a binomial proportion (``None`` when n == 0)."""
    if n <= 0:
        return None
    p = successes / n
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2.0 * n)) / denom
    margin = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n) / denom
    return (max(0.0, centre - margin), min(1.0, centre + margin))


def _extract_bands(quantiles: Any, horizon: int) -> tuple[tuple[float, ...], ...] | None:
    """Pull the q0.1/q0.5/q0.9 XAUUSD paths (nearest level) from a doc/result."""
    if not isinstance(quantiles, dict) or not quantiles:
        return None
    parsed: dict[float, tuple[float, ...]] = {}
    for key, value in quantiles.items():
        try:
            level = float(key)
            path = tuple(float(v) for v in value[0][:horizon])
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        if len(path) == horizon:
            parsed[level] = path

    def pick(target: float) -> tuple[float, ...] | None:
        if not parsed:
            return None
        nearest = min(parsed, key=lambda level: abs(level - target))
        return parsed[nearest]

    q10, q50, q90 = pick(0.1), pick(0.5), pick(0.9)
    if q10 is None or q50 is None or q90 is None:
        return None
    return q10, q50, q90


def _atr_at(bars: Sequence[Bar], period: int = ATR_PERIOD) -> float | None:
    if len(bars) < period:
        return None
    value = atr(bars, period)[-1]
    return value if value > 0 else None


async def _load_bars_around(
    ohlc: OhlcRepository,
    symbol: str,
    timeframe: str,
    anchor_time: int,
    after_bars: int,
) -> tuple[list[Bar], tuple[Bar | None, ...]]:
    """Fetch past bars (for ATR) and the ``after_bars`` bars following the anchor."""
    start = anchor_time - ATR_LOOKBACK_BARS * BAR_SECONDS
    end = anchor_time + after_bars * BAR_SECONDS
    bars = await ohlc.get_range(  # type: ignore[arg-type]
        symbol,
        timeframe,
        start,
        end,
        limit=ATR_LOOKBACK_BARS + after_bars + 16,
    )
    past = [bar for bar in bars if bar.time <= anchor_time]
    by_time = {bar.time: bar for bar in bars}
    after: list[Bar | None] = []
    for h in range(1, after_bars + 1):
        after.append(by_time.get(anchor_time + h * BAR_SECONDS))
    return past, tuple(after)


async def _record_from_doc(
    doc: dict[str, Any], ohlc: OhlcRepository, horizon: int, after_bars: int
) -> ForecastRecord | None:
    raw_point = doc.get("forecast")
    last_closes = doc.get("lastCloses")
    if not isinstance(raw_point, list) or not raw_point:
        return None
    if not isinstance(last_closes, list) or not last_closes:
        return None
    try:
        point = tuple(float(v) for v in raw_point[0][:horizon])
        last_close = float(last_closes[0])
        anchor = int(doc.get("timestamp") or doc.get("maxBarTime") or 0)
        symbol = str(doc.get("symbol"))
        timeframe = str(doc.get("timeframe") or "")
    except (TypeError, ValueError, IndexError):
        return None
    if len(point) < horizon or last_close <= 0 or anchor <= 0:
        return None
    bands = _extract_bands(doc.get("quantiles"), horizon)
    if bands is None:
        return None
    past, after = await _load_bars_around(ohlc, symbol, timeframe, anchor, after_bars)
    return ForecastRecord(
        source="stored",
        anchor_time=anchor,
        last_close=last_close,
        point=point,
        q10=bands[0],
        q50=bands[1],
        q90=bands[2],
        bars_after=after,
        atr_at_anchor=_atr_at(past),
    )


async def _load_stored_records(
    db: Any, ohlc: OhlcRepository, symbol: str, horizon: int, after_bars: int
) -> tuple[list[ForecastRecord], int]:
    docs = await db[PREDICTIONS].find({"success": True}).sort("timestamp", 1).to_list(length=10_000)
    records: list[ForecastRecord] = []
    dropped = 0
    for doc in docs:
        if str(doc.get("symbol") or "") != symbol:
            continue
        record = await _record_from_doc(doc, ohlc, horizon, after_bars)
        if record is None:
            dropped += 1
            continue
        records.append(record)
    return records, dropped


# --- metrics ------------------------------------------------------------------


def _direction_rows(
    records: Sequence[ForecastRecord], horizon: int, point_index: int
) -> list[dict[str, Any]]:
    """Per-horizon-bar direction hit-rate; ``point_index`` selects the forecast step."""
    rows: list[dict[str, Any]] = []
    for h in range(1, horizon + 1):
        hits = 0
        n = 0
        flats = 0
        for record in records:
            realized = record.realized(h)
            if realized is None:
                continue
            forecast_sign = _sign(record.point[point_index] - record.last_close)
            realized_sign = _sign(realized - record.last_close)
            if forecast_sign == 0:
                flats += 1
                continue
            if realized_sign == 0:
                continue
            n += 1
            if forecast_sign == realized_sign:
                hits += 1
        rows.append(
            {
                "bar": h,
                "n": n,
                "hits": hits,
                "flat_forecast": flats,
                "hit_rate": (hits / n) if n else None,
            }
        )
    return rows


def _direction_6h(records: Sequence[ForecastRecord], horizon: int) -> dict[str, Any]:
    """Terminal point-path sign vs the realized 24-bar (6 h) move."""
    hits = 0
    n = 0
    for record in records:
        realized = record.realized(HORIZON_6H_BARS)
        if realized is None:
            continue
        forecast_sign = _sign(record.point[horizon - 1] - record.last_close)
        realized_sign = _sign(realized - record.last_close)
        if forecast_sign == 0 or realized_sign == 0:
            continue
        n += 1
        if forecast_sign == realized_sign:
            hits += 1
    return {
        "n": n,
        "hits": hits,
        "hit_rate": (hits / n) if n else None,
        "wilson_95": _wilson_interval(hits, n),
    }


def _coverage_rows(records: Sequence[ForecastRecord], horizon: int) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    pooled_in = 0
    pooled_med = 0
    pooled_n = 0
    for h in range(1, horizon + 1):
        n = 0
        in_band = 0
        below_med = 0
        for record in records:
            realized = record.realized(h)
            if realized is None:
                continue
            n += 1
            if record.q10[h - 1] <= realized <= record.q90[h - 1]:
                in_band += 1
            if realized <= record.q50[h - 1]:
                below_med += 1
        rows.append(
            {
                "bar": h,
                "n": n,
                "coverage_80": (in_band / n) if n else None,
                "coverage_50": (below_med / n) if n else None,
            }
        )
        pooled_in += in_band
        pooled_med += below_med
        pooled_n += n
    return {
        "per_bar": rows,
        "n": pooled_n,
        "coverage_80": (pooled_in / pooled_n) if pooled_n else None,
        "coverage_50": (pooled_med / pooled_n) if pooled_n else None,
        "coverage_80_wilson_95": _wilson_interval(pooled_in, pooled_n),
        "coverage_50_wilson_95": _wilson_interval(pooled_med, pooled_n),
    }


def _band_vs_move(records: Sequence[ForecastRecord], horizon: int) -> dict[str, Any]:
    bands: list[float] = []
    moves: list[float] = []
    for record in records:
        realized = record.realized(horizon)
        if realized is None:
            continue
        bands.append(record.q90[horizon - 1] - record.q10[horizon - 1])
        moves.append(abs(realized - record.last_close))
    band_median = _median(bands)
    move_median = _median(moves)
    ratio = (
        band_median / move_median
        if band_median is not None and move_median not in (None, 0.0)
        else None
    )
    return {
        "n": len(bands),
        "terminal_band_median": band_median,
        "realized_move_median": move_median,
        "band_over_move_ratio": ratio,
    }


def _simulate_trades(
    records: Sequence[ForecastRecord], horizon: int, costs: CostConfig
) -> list[Trade]:
    trades: list[Trade] = []
    for record in records:
        if record.atr_at_anchor is None:
            continue
        terminal = record.point[horizon - 1]
        forecast_sign = _sign(terminal - record.last_close)
        if forecast_sign == 0:
            continue
        direction = "long" if forecast_sign > 0 else "short"
        entry_mid = record.last_close
        sl_dist = record.atr_at_anchor * ATR_SL_MULTIPLIER
        tp_dist = sl_dist * RISK_REWARD
        if direction == "long":
            stop, target = entry_mid - sl_dist, entry_mid + tp_dist
        else:
            stop, target = entry_mid + sl_dist, entry_mid - tp_dist
        exit_mid: float | None = None
        exit_reason = "horizon"
        for h in range(1, horizon + 1):
            bar = record.bars_after[h - 1]
            if bar is None:
                continue
            if direction == "long":
                if bar.low <= stop:
                    exit_mid, exit_reason = stop, "sl"
                    break
                if bar.high >= target:
                    exit_mid, exit_reason = target, "tp"
                    break
            else:
                if bar.high >= stop:
                    exit_mid, exit_reason = stop, "sl"
                    break
                if bar.low <= target:
                    exit_mid, exit_reason = target, "tp"
                    break
        if exit_mid is None:
            terminal_bar = record.bars_after[horizon - 1]
            if terminal_bar is None:
                continue
            exit_mid = terminal_bar.close
        entry_fill = entry_fill_price(entry_mid, direction, costs)  # type: ignore[arg-type]
        exit_fill = exit_fill_price(exit_mid, direction, costs)  # type: ignore[arg-type]
        gross = exit_fill - entry_fill
        if direction == "short":
            gross = -gross
        pnl = gross * TRADE_LOTS * GOLD_CONTRACT_SIZE - 2.0 * costs.commission_usd_per_side
        move_pct = abs((terminal - entry_mid) / entry_mid * 100.0)
        trades.append(
            Trade(
                direction=direction,
                exit_reason=exit_reason,
                pnl_usd=pnl,
                move_pct_abs=move_pct,
            )
        )
    return trades


def _sweep(trades: Sequence[Trade]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    rows: list[dict[str, Any]] = []
    for threshold in THRESHOLD_GRID:
        selected = [t for t in trades if t.move_pct_abs + 1e-12 >= threshold]
        n = len(selected)
        wins = sum(1 for t in selected if t.pnl_usd > 0)
        net = sum(t.pnl_usd for t in selected)
        rows.append(
            {
                "threshold_pct": threshold,
                "n_trades": n,
                "win_rate": (wins / n) if n else None,
                "net_pnl_usd_per_0.01lot": net if n else None,
                "expectancy_usd_per_0.01lot": (net / n) if n else None,
            }
        )
    eligible = [row for row in rows if row["n_trades"] > 0]
    best = (
        max(eligible, key=lambda row: (row["expectancy_usd_per_0.01lot"], -row["threshold_pct"]))
        if eligible
        else None
    )
    return rows, best


def _compute_metrics(
    records: Sequence[ForecastRecord], horizon: int, costs: CostConfig
) -> dict[str, Any]:
    direction = _direction_rows(records, horizon, horizon - 1)
    terminal = direction[-1] if direction else {"n": 0, "hit_rate": None, "flat_forecast": 0}
    trades = _simulate_trades(records, horizon, costs)
    sweep_rows, best = _sweep(trades)
    wins = sum(1 for t in trades if t.pnl_usd > 0)
    net = sum(t.pnl_usd for t in trades)
    return {
        "n_records": len(records),
        "direction_per_bar": direction,
        "hit_rate_12bar": terminal.get("hit_rate"),
        "hit_rate_12bar_n": terminal.get("n"),
        "hit_rate_12bar_flat_forecast": terminal.get("flat_forecast"),
        "hit_rate_12bar_wilson_95": _wilson_interval(
            int(terminal.get("hits") or 0), int(terminal.get("n") or 0)
        ),
        "hit_rate_6h": _direction_6h(records, horizon),
        "coverage": _coverage_rows(records, horizon),
        "band_vs_move": _band_vs_move(records, horizon),
        "execution": {
            "trades": len(trades),
            "win_rate": (wins / len(trades)) if trades else None,
            "net_pnl_usd_per_0.01lot": net if trades else None,
            "expectancy_usd_per_0.01lot": (net / len(trades)) if trades else None,
            "by_exit_reason": _exit_counts(trades),
        },
        "threshold_sweep": sweep_rows,
        "best_threshold_pct": best["threshold_pct"] if best else None,
        "expectancy_at_best": best["expectancy_usd_per_0.01lot"] if best else None,
        "trades_at_best": best["n_trades"] if best else 0,
    }


def _exit_counts(trades: Sequence[Trade]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for trade in trades:
        counts[trade.exit_reason] = counts.get(trade.exit_reason, 0) + 1
    return counts


# --- optional sample extension via real TimesFM -------------------------------


async def _extend_records(ohlc: OhlcRepository, horizon: int, count: int) -> list[ForecastRecord]:
    try:
        from app.settings import get_settings as _get_settings
    except Exception as exc:  # noqa: BLE001 - optional path must never crash the report
        print(f"[extend] settings unavailable: {exc}")
        return []

    settings = _get_settings()
    config = replace(ForecastConfig.from_settings(settings), horizon_bars=horizon)
    gold, dxy = config.gold_symbol, config.dxy_symbol
    timeframe = config.timeframe
    need = config.context_bars + HORIZON_6H_BARS + count * EXTEND_STRIDE_BARS + 10
    recent = await ohlc.get_latest(gold, timeframe, need)
    lo = config.context_bars - 1
    hi = len(recent) - HORIZON_6H_BARS - 1
    if hi <= lo:
        print(f"[extend] insufficient history ({len(recent)} bars); skipping extension.")
        return []
    if count == 1:
        indices = [hi]
    else:
        indices = sorted({lo + round((hi - lo) * i / (count - 1)) for i in range(count)})

    print(f"[extend] running TimesFM over {len(indices)} historical windows (slow)...")
    forecaster = TimesfmForecaster(config)
    records: list[ForecastRecord] = []
    for index in indices:
        anchor_bar = recent[index]
        xau_ctx = recent[index - config.context_bars + 1 : index + 1]
        slack = (config.max_dxy_fill + DXY_SPINE_SLACK) * BAR_SECONDS
        dxy_bars = await ohlc.get_range(
            dxy,
            timeframe,
            xau_ctx[0].time - slack,
            anchor_bar.time,
            limit=config.context_bars + config.max_dxy_fill + DXY_SPINE_SLACK + 16,
        )
        try:
            window = align_and_fill(xau_ctx, dxy_bars, config)
        except ForecastError as exc:
            print(f"[extend] window {anchor_bar.time} skipped: {exc}")
            continue
        try:
            result = await forecaster.forecast(window)
        except Exception as exc:  # noqa: BLE001 - a bad window must not abort the run
            print(f"[extend] forecast {anchor_bar.time} raised: {exc}")
            continue
        if not result.success or result.point is None:
            print(
                f"[extend] forecast {anchor_bar.time} failed "
                f"(checkpoint/unavailable?): {result.error_code}"
            )
            break
        bands = _extract_bands(result.quantiles, horizon)
        if bands is None:
            print(f"[extend] forecast {anchor_bar.time} had no usable quantiles.")
            continue
        after = tuple(recent[index + h] for h in range(1, HORIZON_6H_BARS + 1))
        records.append(
            ForecastRecord(
                source="extended",
                anchor_time=anchor_bar.time,
                last_close=float(result.last_closes[0]),
                point=tuple(float(v) for v in result.point[0][:horizon]),
                q10=bands[0],
                q50=bands[1],
                q90=bands[2],
                bars_after=after,
                atr_at_anchor=_atr_at(xau_ctx),
            )
        )
    print(f"[extend] produced {len(records)} usable historical forecasts.")
    return records


# --- reporting ----------------------------------------------------------------


def _fmt(value: float | None, digits: int = 4) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def _print_metrics(label: str, metrics: dict[str, Any], horizon: int) -> None:
    print(f"\n=== {label} (n={metrics['n_records']}) ===")
    print("\n-- Direction hit-rate (point-path sign vs realized) --")
    print(f"{'bar':>4} {'n':>4} {'hit_rate':>9} {'flat_fc':>8}")
    for row in metrics["direction_per_bar"]:
        print(f"{row['bar']:>4} {row['n']:>4} {_fmt(row['hit_rate']):>9} {row['flat_forecast']:>8}")
    six = metrics["hit_rate_6h"]
    print(
        f"6h (24 bar): n={six['n']} hit_rate={_fmt(six['hit_rate'])} "
        f"wilson95={_fmt_pair(six['wilson_95'])}"
    )

    print("\n-- Quantile coverage (nominal 0.80 / 0.50) --")
    print(f"{'bar':>4} {'n':>4} {'cov_80':>8} {'cov_50':>8}")
    for row in metrics["coverage"]["per_bar"]:
        print(
            f"{row['bar']:>4} {row['n']:>4} {_fmt(row['coverage_80']):>8} "
            f"{_fmt(row['coverage_50']):>8}"
        )
    cov = metrics["coverage"]
    print(
        f"pooled: n={cov['n']} cov_80={_fmt(cov['coverage_80'])} "
        f"wilson95={_fmt_pair(cov['coverage_80_wilson_95'])} | "
        f"cov_50={_fmt(cov['coverage_50'])} wilson95={_fmt_pair(cov['coverage_50_wilson_95'])}"
    )

    band = metrics["band_vs_move"]
    print("\n-- Terminal band width vs realized |move| --")
    print(
        f"n={band['n']} band_median={_fmt(band['terminal_band_median'], 2)} "
        f"move_median={_fmt(band['realized_move_median'], 2)} "
        f"ratio={_fmt(band['band_over_move_ratio'], 3)}"
    )

    ex = metrics["execution"]
    print("\n-- Execution sim (follow point path, ATR SL/TP, costs on) --")
    print(
        f"trades={ex['trades']} win_rate={_fmt(ex['win_rate'])} "
        f"net_pnl={_fmt(ex['net_pnl_usd_per_0.01lot'], 3)} "
        f"expectancy={_fmt(ex['expectancy_usd_per_0.01lot'], 4)} "
        f"exits={ex['by_exit_reason']}"
    )
    print("\n-- Move-pct threshold sweep (expectancy per 0.01 lot) --")
    print(f"{'thr_%':>7} {'n':>4} {'win_rate':>9} {'net_pnl':>10} {'expectancy':>11}")
    for row in metrics["threshold_sweep"]:
        print(
            f"{row['threshold_pct']:>7.3f} {row['n_trades']:>4} "
            f"{_fmt(row['win_rate']):>9} {_fmt(row['net_pnl_usd_per_0.01lot'], 3):>10} "
            f"{_fmt(row['expectancy_usd_per_0.01lot'], 4):>11}"
        )
    print(
        f"best_threshold={_fmt(metrics['best_threshold_pct'], 3)} "
        f"expectancy_at_best={_fmt(metrics['expectancy_at_best'], 4)} "
        f"(trades={metrics['trades_at_best']})"
    )


def _fmt_pair(pair: tuple[float, float] | None) -> str:
    return "n/a" if pair is None else f"[{pair[0]:.3f}, {pair[1]:.3f}]"


def _verdict(stored: dict[str, Any], usable: int) -> tuple[str, dict[str, Any]]:
    if usable < MIN_USABLE_PREDICTIONS:
        return "insufficient_data", {
            "supported": False,
            "reason": f"n={usable} < {MIN_USABLE_PREDICTIONS} usable predictions",
        }
    wilson = stored["hit_rate_12bar_wilson_95"]
    clearly_above = wilson is not None and wilson[0] > 0.5
    expectancy = stored["expectancy_at_best"]
    positive = expectancy is not None and expectancy > 0
    supported = clearly_above and positive
    return (
        "method_b_supported" if supported else "method_b_not_supported",
        {
            "supported": supported,
            "hit_rate_12bar": stored["hit_rate_12bar"],
            "hit_rate_12bar_wilson_95": wilson,
            "clearly_above_50pct": clearly_above,
            "expectancy_at_best": expectancy,
            "expectancy_positive": positive,
        },
    )


async def _main() -> int:
    args = _parse_args()
    settings = get_settings()
    symbol = settings.mt5_symbol_gold
    horizon = max(1, args.horizon)
    costs = CostConfig()

    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        ohlc = OhlcRepository(db)
        stored_records, dropped = await _load_stored_records(
            db, ohlc, symbol, horizon, HORIZON_6H_BARS
        )
        print("== TimesFM calibration harness (P1-1) ==")
        print(
            f"db={settings.mongodb_db} symbol={symbol} horizon={horizon} "
            f"costs(spread={costs.spread_usd}, slippage={costs.slippage_usd_per_side}, "
            f"commission={costs.commission_usd_per_side})"
        )
        print(f"stored usable predictions={len(stored_records)} dropped={dropped}")
        stored = _compute_metrics(stored_records, horizon, costs)
        _print_metrics("STORED predictions", stored, horizon)

        extended: dict[str, Any] | None = None
        if args.extend > 0:
            ext_records = await _extend_records(ohlc, horizon, args.extend)
            if ext_records:
                extended = _compute_metrics(ext_records, horizon, costs)
                _print_metrics("EXTENDED historical windows", extended, horizon)
            else:
                print("[extend] no historical forecasts produced; nothing to report.")

        if len(stored_records) < MIN_USABLE_PREDICTIONS:
            print(
                f"\nWARNING: only {len(stored_records)} usable stored predictions "
                f"(< {MIN_USABLE_PREDICTIONS}); metrics are indicative only."
            )

        verdict, verdict_detail = _verdict(stored, len(stored_records))
        verdict_label = {
            "method_b_supported": "Method B supported",
            "method_b_not_supported": "Method B NOT supported",
            "insufficient_data": (
                f"insufficient data (n={len(stored_records)} < {MIN_USABLE_PREDICTIONS})"
            ),
        }[verdict]
        print(f"\nVERDICT: {verdict_label}")
        print("  rule: 12-bar Wilson95 low > 0.50 AND expectancy_at_best > 0")
        print(f"  observed: {verdict_detail}")

        summary = {
            "n_predictions": len(stored_records),
            "n_predictions_dropped": dropped,
            "harness": {
                "symbol": symbol,
                "horizon_bars": horizon,
                "db": settings.mongodb_db,
                "atr_period": ATR_PERIOD,
                "atr_sl_multiplier": ATR_SL_MULTIPLIER,
                "risk_reward": RISK_REWARD,
                "trade_lots": TRADE_LOTS,
                "threshold_grid_pct": list(THRESHOLD_GRID),
                "costs": {
                    "spread_usd": costs.spread_usd,
                    "slippage_usd_per_side": costs.slippage_usd_per_side,
                    "commission_usd_per_side": costs.commission_usd_per_side,
                },
            },
            "hit_rate_12bar": stored["hit_rate_12bar"],
            "coverage_80": stored["coverage"]["coverage_80"],
            "coverage_50": stored["coverage"]["coverage_50"],
            "terminal_band_median": stored["band_vs_move"]["terminal_band_median"],
            "realized_move_median": stored["band_vs_move"]["realized_move_median"],
            "best_threshold_pct": stored["best_threshold_pct"],
            "expectancy_at_best": stored["expectancy_at_best"],
            "verdict": verdict,
            "verdict_detail": verdict_detail,
            "stored": stored,
            "extended": extended,
        }
        print("\n--- JSON SUMMARY ---")
        print(json.dumps(summary, indent=2, sort_keys=False))
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(summary, indent=2), encoding="utf-8")
            print(f"\nWrote JSON summary to {args.json_out}")
        return 0
    finally:
        await close_db(client)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
