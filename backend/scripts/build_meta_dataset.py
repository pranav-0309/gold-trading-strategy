"""Phase 4.1/4.2: build the meta-label dataset from the DB (roadmap 4.1/4.2).

Pure-DB builder — **no backtest, no MT5, no network**. For every historical M15
bar in the requested window it reconstructs the detector candidate exactly as
the backtest does (same cumulative H1/H4 slicing as
:meth:`app.backtest.bt_strategy.GoldStrategy._on_bar`), assigns triple-barrier
labels, and assembles the doc 03 §3.2 feature row. Only bars where a setup
fires are emitted.

Label (doc 03 §3.1): for each setup at ``t0`` with side ``s`` (=+1 long/-1 short)
and stop distance ``d`` (``risk_engine.sl_distance_from_atr(atr, risk_cfg)``):

* ``PT_k = entry + s·k·d`` for ``k ∈ {1, 2}``, ``SL = entry − s·d``;
* vertical barrier ``N = 8`` M15 bars;
* ``label_k = 1`` iff PT is touched first (or the vertical-bar close is
  favourable), else 0; a bar touching both counts as SL (pessimistic tie-break).

The purge span per row is ``(entry_index, entry_index + N)`` and López de Prado
uniqueness weights are emitted as the ``weight`` column.

Run from ``backend/``::

    uv run python scripts/build_meta_dataset.py
    uv run python scripts/build_meta_dataset.py --from 2024-03-01 --to 2024-04-01

Output: a CSV under ``backend/data/meta/`` with the timestamp, label, weight and
every feature in :data:`app.meta.model.FEATURE_COLUMNS`.
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import bisect
import csv
import math
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.backtest import validation as bt_validation
from app.backtest.warmup import WARMUP_BARS, WEEKEND_SLACK_SECONDS
from app.broker.base import Bar
from app.db.client import close_db, connect_db, get_database
from app.db.repositories import OhlcRepository
from app.forecast.repository import band_width_from_document
from app.meta import features as meta_features
from app.meta.model import (
    DIRECTION_CODES,
    FEATURE_COLUMNS,
    PRIMARY_DIRECTION_CODES,
    SESSION_CODES,
    VERTICAL_BARRIER_BARS,
)
from app.risk import engine as risk_engine
from app.risk.session import session_for_timestamp
from app.settings import get_settings
from app.strategy import detector, indicators
from app.strategy.params import StrategyParams

GOLD_DEFAULT = "XAUUSD-VIP"
DXY_DEFAULT = "USDX."
FULL_WINDOW = ("2024-02-20", "2026-10-08")
M15_SECONDS = 900
#: A 252-trading-day ATR percentile window in M15 bars (96 bars/day).
ATR_252D_BARS = 252 * 96
#: Cap for the consecutive-higher-lows / lower-highs run length.
CONSECUTIVE_CAP = 50
#: Default output path.
DEFAULT_OUT = BACKEND_DIR / "data" / "meta" / "meta_dataset.csv"


def _parse_day(value: str) -> int:
    """ISO date -> UTC midnight epoch seconds."""
    return int(datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC).timestamp())


def _direction_code(value: str | None) -> int:
    """Encode a raw direction/sentiment string onto the shared feature vocab.

    Mirrors :func:`app.meta.features._vote_to_feature` (kept local to stay
    independent of a private helper) so builder and service agree.
    """
    if value in ("long", "bullish", "up"):
        return DIRECTION_CODES["long"]
    if value in ("short", "bearish", "down"):
        return DIRECTION_CODES["short"]
    if value in ("neutral", "none", "flat"):
        return DIRECTION_CODES["flat"]
    return DIRECTION_CODES["missing"]


def _code_to_feature(code: int) -> str:
    """Inverse of :func:`_direction_code` onto the ``features`` vocabulary."""
    for name, value in DIRECTION_CODES.items():
        if value == code:
            return name
    return "missing"


def triple_barrier_labels(
    bars: Sequence[Bar],
    entry_index: int,
    direction: str,
    entry: float,
    sl_distance: float,
    *,
    n_bars: int = VERTICAL_BARRIER_BARS,
    ks: tuple[float, ...] = (1.0, 2.0),
) -> dict[float, int]:
    """Triple-barrier labels for one candidate (pure, pessimistic tie-break)."""
    side = 1.0 if direction == "long" else -1.0
    last = min(entry_index + n_bars, len(bars) - 1)
    out: dict[float, int] = {}
    for k in ks:
        pt = entry + side * k * sl_distance
        sl = entry - side * sl_distance
        label = 0
        for j in range(entry_index + 1, last + 1):
            bar = bars[j]
            pt_hit = bar.high >= pt if side > 0 else bar.low <= pt
            sl_hit = bar.low <= sl if side > 0 else bar.high >= sl
            if sl_hit:  # pessimistic: a bar touching both counts as SL
                label = 0
                break
            if pt_hit:
                label = 1
                break
        else:
            label = 1 if (bars[last].close - entry) * side > 0 else 0
        out[k] = label
    return out


def _pct_rank(values: np.ndarray, current: float) -> float:
    """Fraction of finite ``values`` at or below ``current`` (NaN when empty)."""
    arr = values[np.isfinite(values)]
    if arr.size == 0 or not math.isfinite(current):
        return float("nan")
    return float(np.mean(arr <= current))


def _consecutive_extreme(bars: Sequence[Bar], j: int, *, higher_lows: bool) -> int:
    """Run length of consecutively higher lows (or lower highs) ending at ``j``."""
    run = 0
    i = j
    while i > 0 and run < CONSECUTIVE_CAP:
        prev, cur = bars[i - 1], bars[i]
        ok = cur.low > prev.low if higher_lows else cur.high < prev.high
        if not ok:
            break
        run += 1
        i -= 1
    return run


def _realized_vol(log_returns: np.ndarray, end: int, window: int) -> float:
    """Std-dev of the ``window`` log returns ending just before bar ``end``."""
    start = max(0, end - window)
    seg = log_returns[start:end]
    seg = seg[np.isfinite(seg)]
    return float(np.std(seg, ddof=1)) if seg.size >= 2 else float("nan")


def _dxy_features(
    dxy_times: Sequence[int],
    dxy_closes: np.ndarray,
    bar_time: int,
    gold_returns: np.ndarray,
    end: int,
) -> tuple[float, float]:
    """``(dxy_change, dxy_correlation_state)`` at ``bar_time`` (NaN when absent)."""
    if not dxy_times:
        return float("nan"), float("nan")
    idx = bisect.bisect_right(dxy_times, bar_time) - 1
    if idx < 20:
        return float("nan"), float("nan")
    prior = dxy_closes[idx - 20]
    change = float(dxy_closes[idx] - prior) if prior != 0 else float("nan")
    dxy_returns = np.diff(np.log(np.maximum(dxy_closes[idx - 20 : idx + 1], 1e-9)))
    gold_window = gold_returns[max(0, end - 20) : end]
    n = min(len(dxy_returns), len(gold_window))
    state = float("nan")
    if n >= 5:
        corr = float(np.corrcoef(dxy_returns[-n:], gold_window[-n:])[0, 1])
        if math.isfinite(corr):
            state = float(np.sign(corr))
    return change, state


def _forecast_events(docs: Sequence[Mapping[str, Any]]) -> list[tuple[int, int, float]]:
    """Sorted ``(t_ms, direction_code, band_width_percentile)`` prediction events.

    The band-width percentile uses only *prior* successful forecasts (the model's
    own recent widths), so no event sees its own or a future band.
    """
    ordered = sorted(docs, key=lambda d: int(d.get("maxBarTime", 0)))
    widths: list[float] = []
    events: list[tuple[int, int, float]] = []
    for doc in ordered:
        width = band_width_from_document(doc)
        direction_code = DIRECTION_CODES["missing"]
        point = doc.get("forecast")
        last_closes = doc.get("lastCloses") or (0.0, 0.0)
        try:
            result = _reconstructed_forecast(doc, point, last_closes)
            direction_code = DIRECTION_CODES[meta_features.timesfm_direction(result)]
        except Exception:  # noqa: BLE001 - a malformed doc is a missing feature
            direction_code = DIRECTION_CODES["missing"]
        band_pct = (
            _pct_rank(np.asarray(widths, dtype=float), width)
            if width is not None
            else float("nan")
        )
        events.append((int(doc.get("maxBarTime", 0)) * 1000, direction_code, band_pct))
        if width is not None:
            widths.append(width)
    return events


def _reconstructed_forecast(
    doc: Mapping[str, Any], point: Any, last_closes: Any
) -> Any:
    """Rebuild a minimal ``ForecastResult`` for the direction feature (pure)."""
    from app.forecast.interface import ForecastResult

    xau = tuple(tuple(float(v) for v in path) for path in (point or ()))
    return ForecastResult(
        success=bool(doc.get("success", True)),
        model_id=str(doc.get("checkpointId", "")),
        timeframe=str(doc.get("timeframe", "M15")),
        symbol_gold=str(doc.get("symbol", GOLD_DEFAULT)),
        symbol_dxy=str(doc.get("symbolDxy", DXY_DEFAULT)),
        context_bars=int(doc.get("contextBars", 0)),
        horizon_bars=int(doc.get("horizonBars", 0)),
        last_closes=(float(last_closes[0]), float(last_closes[1])),
        point=xau or None,
    )


def _agent_events(docs: Sequence[Mapping[str, Any]]) -> list[tuple[int, dict[str, int]]]:
    """Sorted ``(t_ms, {agent: direction_code})`` pipeline-run events."""
    events: list[tuple[int, dict[str, int]]] = []
    for doc in sorted(docs, key=lambda d: int(d.get("triggeredAt", 0))):
        codes: dict[str, int] = {}
        for step in doc.get("steps", []) or ():
            agent = step.get("agent")
            output = step.get("output") or {}
            if not isinstance(output, dict):
                continue
            raw = output.get("direction", output.get("sentiment"))
            if isinstance(agent, str):
                codes[agent] = _direction_code(raw if isinstance(raw, str) else None)
        events.append((int(doc.get("triggeredAt", 0)), codes))
    return events


def _trailing_hit_rate(trades: Sequence[Mapping[str, Any]], t_ms: int) -> float:
    """Primary hit-rate over trades closed at or before ``t_ms`` (strictly past).

    The current/future trade is excluded by construction (only ``closedAt <=
    t_ms`` counts). ``NaN`` until at least one closed trade exists.
    """
    wins = losses = 0
    for trade in trades:
        if int(trade.get("closedAt", 0)) > t_ms:
            continue
        outcome = trade.get("outcome")
        if outcome == "win":
            wins += 1
        elif outcome == "loss":
            losses += 1
    total = wins + losses
    return float(wins / total) if total > 0 else float("nan")


def _last_event_index(events: Sequence[tuple[int, Any]], t_ms: int) -> int:
    """Index of the last event with timestamp ``<= t_ms`` (-1 when none)."""
    if not events:
        return -1
    times = [event[0] for event in events]
    return bisect.bisect_right(times, t_ms) - 1


def _build_feature_row(
    *,
    cursor: int,
    bar: Bar,
    setup_dir: str,
    atr_all: np.ndarray,
    closes: np.ndarray,
    log_returns: np.ndarray,
    bars: Sequence[Bar],
    period: int,
    dxy: tuple[Sequence[int], np.ndarray],
    forecast_events: Sequence[tuple[int, int, float]],
    agent_events: Sequence[tuple[int, dict[str, int]]],
    trades: Sequence[Mapping[str, Any]],
) -> dict[str, float]:
    """Assemble one feature row from precomputed arrays (pure)."""
    atr_idx = cursor - (period - 1)
    atr_now = float(atr_all[atr_idx]) if atr_idx >= 0 else float("nan")
    pct_20 = _pct_rank(atr_all[max(0, atr_idx - 20) : atr_idx], atr_now)
    pct_252 = _pct_rank(
        atr_all[max(0, atr_idx - ATR_252D_BARS) : atr_idx], atr_now
    )
    moment = datetime.fromtimestamp(bar.time, tz=UTC)
    session = session_for_timestamp(bar.time * 1000)
    lookback = max(1, period)
    window = bars[max(0, cursor - lookback) : cursor]
    if window:
        win_high = max(b.high for b in window)
        win_low = min(b.low for b in window)
    else:
        win_high, win_low = bar.high, bar.low
    if setup_dir == "short":
        dist = (bar.close - win_low) / atr_now if atr_now > 0 else float("nan")
    else:
        dist = (win_high - bar.close) / atr_now if atr_now > 0 else float("nan")
    dxy_change, dxy_state = _dxy_features(dxy[0], dxy[1], bar.time, log_returns, cursor)
    fcast_idx = _last_event_index(forecast_events, bar.time * 1000)
    timesfm_code = forecast_events[fcast_idx][1] if fcast_idx >= 0 else DIRECTION_CODES["missing"]
    timesfm_band = forecast_events[fcast_idx][2] if fcast_idx >= 0 else float("nan")
    agent_idx = _last_event_index(agent_events, bar.time * 1000)
    codes = agent_events[agent_idx][1] if agent_idx >= 0 else {}
    tech = codes.get("technical", DIRECTION_CODES["missing"])
    fcast_agent = codes.get("forecast", DIRECTION_CODES["missing"])
    disagreement = (
        meta_features.forecast_vs_technical_disagreement(
            _code_to_feature(tech), _code_to_feature(fcast_agent)
        )
        if agent_idx >= 0
        else False
    )
    return {
        "atr_percentile_20": pct_20,
        "atr_percentile_252d": pct_252,
        "session_code": float(SESSION_CODES.get(session, -1)),
        "hour_utc": float(moment.hour),
        "day_of_week": float(moment.weekday()),
        "dist_from_session_extreme_atr": dist,
        "consecutive_higher_lows": float(_consecutive_extreme(bars, cursor, higher_lows=True)),
        "consecutive_lower_highs": float(_consecutive_extreme(bars, cursor, higher_lows=False)),
        "realized_vol_5": _realized_vol(log_returns, cursor, 5),
        "realized_vol_20": _realized_vol(log_returns, cursor, 20),
        "dxy_change": dxy_change,
        "dxy_correlation_state": dxy_state,
        "minutes_to_usd_high": float("nan"),
        "agent_direction_technical": float(codes.get("technical", DIRECTION_CODES["missing"])),
        "agent_direction_macro": float(codes.get("macro", DIRECTION_CODES["missing"])),
        "agent_direction_forecast": float(codes.get("forecast", DIRECTION_CODES["missing"])),
        "agent_direction_trader": float(codes.get("trader", DIRECTION_CODES["missing"])),
        "timesfm_direction": float(timesfm_code),
        "timesfm_band_width_percentile": timesfm_band,
        "forecast_vs_technical_disagreement": float(disagreement),
        "trailing_primary_hit_rate": _trailing_hit_rate(trades, bar.time * 1000),
        "direction_code": float(PRIMARY_DIRECTION_CODES.get(setup_dir, -1)),
    }


def build_rows(
    m15: Sequence[Bar],
    h1: Sequence[Bar],
    h4: Sequence[Bar],
    *,
    sparams: StrategyParams,
    risk_cfg: Any,
    start_s: int,
    end_s: int,
    dxy: tuple[Sequence[int], np.ndarray],
    forecast_docs: Sequence[Mapping[str, Any]],
    agent_docs: Sequence[Mapping[str, Any]],
    trades: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Replay the backtest's detector loop and emit one row per setup (pure)."""
    period = sparams.atr_period
    atr_all = np.asarray(indicators.atr(m15, period), dtype=float)
    closes = np.asarray([b.close for b in m15], dtype=float)
    log_returns = np.diff(np.log(np.maximum(closes, 1e-9)))
    forecast_events = _forecast_events(forecast_docs)
    agent_events = _agent_events(agent_docs)
    rows: list[dict[str, Any]] = []
    h1_end = 0
    h4_end = 0
    for cursor, bar in enumerate(m15):
        while h1_end < len(h1) and h1[h1_end].time <= bar.time:
            h1_end += 1
        while h4_end < len(h4) and h4[h4_end].time <= bar.time:
            h4_end += 1
        if bar.time < start_s or bar.time > end_s:
            continue
        outcome = detector.evaluate(h4[:h4_end], h1[:h1_end], m15[: cursor + 1], sparams)
        setup = outcome.setup
        if setup is None or outcome.atr is None:
            continue
        sl_distance = risk_engine.sl_distance_from_atr(outcome.atr, risk_cfg)
        if not (sl_distance > 0.0):
            continue
        labels = triple_barrier_labels(
            m15, cursor, setup.direction, setup.trigger_price, sl_distance
        )
        feature_row = _build_feature_row(
            cursor=cursor,
            bar=bar,
            setup_dir=setup.direction,
            atr_all=atr_all,
            closes=closes,
            log_returns=log_returns,
            bars=m15,
            period=period,
            dxy=dxy,
            forecast_events=forecast_events,
            agent_events=agent_events,
            trades=trades,
        )
        rows.append(
            {
                "t0": bar.time * 1000,
                "entry_index": cursor,
                "direction": setup.direction,
                "label_k1": labels[1.0],
                "label_k2": labels[2.0],
                **feature_row,
            }
        )
    return rows


def _write_csv(rows: list[dict[str, Any]], out_path: Path) -> None:
    """Write ``rows`` to ``out_path`` with the fixed column order."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    header = ["t0", "entry_index", "direction", "label_k1", "label_k2", "weight", *FEATURE_COLUMNS]
    with out_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="date_from", default=FULL_WINDOW[0])
    parser.add_argument("--to", dest="date_to", default=FULL_WINDOW[1])
    parser.add_argument("--symbol", default=None)
    parser.add_argument("--dxy", default=DXY_DEFAULT)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--n-bars", type=int, default=VERTICAL_BARRIER_BARS)
    return parser.parse_args()


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    symbol = args.symbol or settings.mt5_symbol_gold
    start_s, end_s = _parse_day(args.date_from), _parse_day(args.date_to) + 86400 - 1
    sparams = StrategyParams()
    risk_cfg = {"atrSlMultiplier": 1.5}

    fetch_start = start_s - 60 * 900 - WEEKEND_SLACK_SECONDS  # level_lookback warm-up
    h4_start = start_s - WARMUP_BARS["H4"] * 14400 - WEEKEND_SLACK_SECONDS
    h1_start = start_s - WARMUP_BARS["H1"] * 3600 - WEEKEND_SLACK_SECONDS

    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        ohlc = OhlcRepository(db)
        m15 = await ohlc.get_range(symbol, "M15", fetch_start, end_s, limit=500_000)
        h1 = await ohlc.get_range(symbol, "H1", h1_start, end_s, limit=500_000)
        h4 = await ohlc.get_range(symbol, "H4", h4_start, end_s, limit=500_000)
        if not m15 or not h1 or not h4:
            print(f"No history for {symbol}; seed with scripts/seed_recent_history.py.")
            return 1
        dxy_bars = await ohlc.get_range(args.dxy, "M15", fetch_start, end_s, limit=500_000)
        forecast_docs = list(db["predictions"].find({"success": True}))
        agent_docs = list(db["agent_logs"].find({}))
        trades = list(db["trades"].find({}))
        dxy = (
            [b.time for b in dxy_bars],
            np.asarray([b.close for b in dxy_bars], dtype=float),
        )
        print(
            f"Loaded {len(m15)} M15 / {len(h1)} H1 / {len(h4)} H4 bars for {symbol}; "
            f"{len(forecast_docs)} forecasts, {len(agent_docs)} runs, {len(trades)} trades."
        )
        rows = build_rows(
            m15,
            h1,
            h4,
            sparams=sparams,
            risk_cfg=risk_cfg,
            start_s=start_s,
            end_s=end_s,
            dxy=dxy,
            forecast_docs=forecast_docs,
            agent_docs=agent_docs,
            trades=trades,
        )
    finally:
        await close_db(client)

    if not rows:
        print(f"No setups in {args.date_from}..{args.date_to}; nothing written.")
        return 1
    spans = [(int(r["entry_index"]), int(r["entry_index"]) + args.n_bars) for r in rows]
    weights = bt_validation.uniqueness_weights(spans)
    for row, weight in zip(rows, weights, strict=True):
        row["weight"] = float(weight)
    out_path = Path(args.out)
    _write_csv(rows, out_path)
    pos1 = sum(int(r["label_k1"]) for r in rows) / len(rows)
    pos2 = sum(int(r["label_k2"]) for r in rows) / len(rows)
    print(f"Wrote {len(rows)} rows to {out_path}")
    print(f"Label positive rate: k1={pos1:.3f} k2={pos2:.3f}")
    return 0


def main() -> int:
    import asyncio

    return asyncio.run(main_async(_parse_args()))


if __name__ == "__main__":
    sys.exit(main())
