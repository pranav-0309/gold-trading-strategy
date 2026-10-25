"""Reproducible Phase 0 study for the opt-in session-transition strategy.

Mongo only: no MT5, no Backtrader, no network. Reproduces §3/§12 of
``docs/plans/2026-10-25-session-transition-0630.md`` from the stored bars:

- signal window = two M5 bars starting at the configured broker HH:MM (default
  06:30 broker, i.e. 03:30 UTC on a UTC+3 broker clock);
- body = ``close(second bar) - open(first bar)``; direction = ``sign(body)``;
  skipped when ``|body| < min_body * ATR(14, M15)``;
- entry = close of the second bar; stop = ``sl * ATR``; optional TP at ``rr`` R;
- hard time exit at the configured broker HH:MM (market, last bar's close);
- net R uses the repo cost model (``CostConfig`` defaults);
- intrabar stops and TPs are assumed filled exactly at their level (no gap slippage).

Run from ``backend/``::

    uv run python scripts/session_transition_study.py --from 2025-04-23 --to 2026-10-23
    uv run python scripts/session_transition_study.py --min-body 0.3 --sl 1.0 --rr 2
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import asyncio
import math
import statistics
import sys
from bisect import bisect_right
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.backtest.costs import CostConfig, round_trip_price_cost
from app.broker.base import Bar
from app.db.client import close_db, connect_db, get_database
from app.db.repositories import OhlcRepository
from app.session_transition.strategy import minutes_of_day
from app.settings import get_settings
from app.strategy.indicators import atr as wilder_atr

ATR_PERIOD = 14
M5_SECONDS = 300
M15_SECONDS = 900
ENTRY_DELAY_SECONDS = 2 * M5_SECONDS  # 03:40 UTC for a 03:30 window
LOOKBACK_DAYS_M15 = 60  # ATR warm-up before the requested window
EXIT_TABLE = ("07:15", "07:30", "07:45")
BODY_GRID = (0.0, 0.2, 0.3, 0.4)
#: 26 half-hour anchors 03:00..15:30 UTC (the plan's placebo grid).
PLACEBO_ANCHORS = [3 * 60 + 30 * i for i in range(26)]
COST = round_trip_price_cost(CostConfig())


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--from", dest="date_from", default="2025-04-23", help="Window start date.")
    parser.add_argument("--to", dest="date_to", default="2026-10-23", help="Window end date.")
    parser.add_argument("--symbol", default=None, help="Gold symbol (default: configured).")
    parser.add_argument(
        "--offset-hours", dest="offset_hours", type=float, default=3.0, help="Broker = UTC + this."
    )
    parser.add_argument("--entry", default="06:30", help="Signal-window start, broker HH:MM.")
    parser.add_argument("--exit", default="07:45", help="Time exit, broker HH:MM.")
    parser.add_argument("--min-body", dest="min_body", type=float, default=0.4, help="x ATR.")
    parser.add_argument("--sl", type=float, default=0.75, help="Stop distance in ATR.")
    parser.add_argument(
        "--rr",
        type=float,
        default=2.0,
        help="Take profit in R for the TP variant; 0 = no TP.",
    )
    return parser.parse_args()


def _day_epochs(day_from: date, day_to: date, utc_minutes: float) -> list[int]:
    """UTC epoch of a clock time (minutes since UTC midnight) for each date."""
    shift = timedelta(minutes=utc_minutes)
    out: list[int] = []
    day = day_from
    while day <= day_to:
        midnight = datetime.combine(day, time(0), tzinfo=UTC)
        out.append(int(midnight.timestamp() + shift.total_seconds()))
        day += timedelta(days=1)
    return out


def _atr_series(m15: Sequence[Bar]) -> tuple[list[int], list[float]]:
    """Wilder ATR(14) on M15, keyed by the OPEN time of each bar it closes on."""
    if len(m15) < ATR_PERIOD:
        return [], []
    values = wilder_atr(m15, ATR_PERIOD)
    first = ATR_PERIOD - 1
    return [bar.time for bar in m15[first:]], values


def _atr_at(times: Sequence[int], values: Sequence[float], cutoff: int) -> float | None:
    """ATR of the last M15 bar whose OPEN is at/before ``cutoff``.

    Callers pass ``window_start - 900``, i.e. the bar that closes exactly at the
    signal-window start.
    """
    index = bisect_right(times, cutoff) - 1
    if index < 0:
        return None
    value = values[index]
    return value if math.isfinite(value) and value > 0 else None


def _simulate_trade(
    m5: dict[int, Bar],
    *,
    entry: float,
    sl_dist: float,
    direction: str,
    rr: float,
    entry_epoch: int,
    exit_epoch: int,
) -> float | None:
    """Walk the M5 bars to the exit and return the net R (SL first on ties)."""
    sign = 1.0 if direction == "long" else -1.0
    sl = entry - sign * sl_dist
    tp = entry + sign * rr * sl_dist if rr > 0 else None
    last_close: float | None = None
    for epoch in range(entry_epoch, exit_epoch, M5_SECONDS):
        bar = m5.get(epoch)
        if bar is None:
            continue
        last_close = bar.close
        hit_sl = bar.low <= sl if direction == "long" else bar.high >= sl
        hit_tp = tp is not None and (bar.high >= tp if direction == "long" else bar.low <= tp)
        if hit_sl:  # conservative: stop wins when both are inside the same bar
            return (sl - entry) * sign / sl_dist - COST / sl_dist
        if hit_tp:
            return rr - COST / sl_dist
    if last_close is None:
        return None
    return ((last_close - entry) * sign - COST) / sl_dist


def _trades(
    pairs: Sequence[tuple[int, int]],
    m5: dict[int, Bar],
    atr_times: Sequence[int],
    atr_values: Sequence[float],
    *,
    min_body: float,
    sl_atr: float,
    rr: float,
    reverse: bool = False,
) -> list[tuple[int, float]]:
    """One net-R observation per signal day that clears the body filter."""
    out: list[tuple[int, float]] = []
    for window_start, exit_epoch in pairs:
        first = m5.get(window_start)
        second = m5.get(window_start + M5_SECONDS)
        if first is None or second is None:
            continue
        atr_value = _atr_at(atr_times, atr_values, window_start - M15_SECONDS)
        if atr_value is None:
            continue
        body = second.close - first.open
        if not math.isfinite(body) or body == 0 or abs(body) < min_body * atr_value:
            continue
        direction = "long" if body > 0 else "short"
        if reverse:
            direction = "short" if direction == "long" else "long"
        entry = second.close
        entry_epoch = window_start + ENTRY_DELAY_SECONDS
        if entry_epoch >= exit_epoch:
            continue
        net_r = _simulate_trade(
            m5,
            entry=entry,
            sl_dist=sl_atr * atr_value,
            direction=direction,
            rr=rr,
            entry_epoch=entry_epoch,
            exit_epoch=exit_epoch,
        )
        if net_r is not None:
            out.append((entry_epoch, net_r))
    return out


def _year_mean(trades: Sequence[tuple[int, float]], year: int) -> float:
    values = [r for epoch, r in trades if datetime.fromtimestamp(epoch, UTC).year == year]
    return statistics.fmean(values) if values else math.nan


def _metrics(trades: Sequence[tuple[int, float]]) -> dict[str, float]:
    rs = [r for _, r in trades]
    n = len(rs)
    mean = statistics.fmean(rs) if rs else math.nan
    t_stat = math.nan
    if n >= 2:
        stdev = statistics.stdev(rs)
        t_stat = mean / (stdev / math.sqrt(n)) if stdev > 0 else 0.0
    gains = sum(r for r in rs if r > 0)
    losses = sum(r for r in rs if r < 0)
    pf = gains / abs(losses) if losses < 0 else math.inf if rs else math.nan
    return {
        "n": float(n),
        "mean": mean,
        "pf": pf,
        "t": t_stat,
        "y2025": _year_mean(trades, 2025),
        "y2026": _year_mean(trades, 2026),
    }


def _r(value: float) -> str:
    return "   n/a  " if math.isnan(value) else f"{value:+.3f}R"


def _pf(value: float) -> str:
    if math.isnan(value):
        return "n/a"
    return "inf" if math.isinf(value) else f"{value:.2f}"


def _t(value: float) -> str:
    # nan t (n<2) must not render as a real +0.00
    return "  n/a" if math.isnan(value) else f"{value:+.2f}"


def _line(label: str, stats: dict[str, float]) -> str:
    return (
        f"{label:<34} n={int(stats['n']):>3}  mean={_r(stats['mean'])}  PF={_pf(stats['pf'])}  "
        f"t={_t(stats['t'])}  2025 {_r(stats['y2025'])}  2026 {_r(stats['y2026'])}"
    )


async def main_async(args: argparse.Namespace) -> int:
    try:
        day_from = date.fromisoformat(args.date_from)
        day_to = date.fromisoformat(args.date_to)
        entry_minutes = minutes_of_day(args.entry)
        exit_minutes = minutes_of_day(args.exit)
    except ValueError as exc:
        print(f"Bad argument: {exc}")
        return 1
    if day_to < day_from:
        print(f"Bad window: --to {day_to} is before --from {day_from}")
        return 1
    if args.sl <= 0 or args.rr < 0 or args.min_body < 0:
        print("Bad argument: --sl must be > 0 and --min-body/--rr must be >= 0")
        return 1
    if exit_minutes <= entry_minutes + 10:
        print(
            f"Bad argument: --exit {args.exit} must be more than 10 minutes after "
            f"--entry {args.entry} (the shipped model rejects exit <= entry + 10 minutes)"
        )
        return 1

    settings = get_settings()
    symbol = args.symbol or settings.mt5_symbol_gold
    offset = args.offset_hours

    try:
        client = await connect_db(settings.mongodb_uri)
    except RuntimeError as exc:
        print(f"{exc}\nIs MongoDB running? The study reads only stored bars.")
        return 1

    try:
        db = get_database(client, settings.mongodb_db)
        ohlc = OhlcRepository(db)
        start = int(datetime.combine(day_from, time(0), tzinfo=UTC).timestamp())
        end = int(datetime.combine(day_to + timedelta(days=1), time(0), tzinfo=UTC).timestamp()) - 1
        m5 = await ohlc.get_range(symbol, "M5", start, end, limit=500_000)
        m15 = await ohlc.get_range(
            symbol, "M15", start - LOOKBACK_DAYS_M15 * 86400, end, limit=500_000
        )
        if not m5:
            print(f"No M5 bars for {symbol} in {day_from}..{day_to}; seed the history first.")
            return 1
        atr_times, atr_values = _atr_series(m15)
        if not atr_times:
            print(f"Not enough M15 bars for ATR({ATR_PERIOD}) on {symbol}; seed the history first.")
            return 1

        m5_by_time = {bar.time: bar for bar in m5}
        entry_ts = _day_epochs(day_from, day_to, entry_minutes - offset * 60)
        exit_ts = _day_epochs(day_from, day_to, exit_minutes - offset * 60)
        pairs = list(zip(entry_ts, exit_ts, strict=True))
        signal_days = sum(
            1
            for ws, _ in pairs
            if ws in m5_by_time
            and ws + M5_SECONDS in m5_by_time
            and _atr_at(atr_times, atr_values, ws - M15_SECONDS) is not None
        )
        if signal_days == 0:
            print(f"No signal days for {symbol} in {day_from}..{day_to} (missing M5 windows).")
            return 1

        anchor_utc = entry_minutes - offset * 60
        anchor_hhmm = f"{int(anchor_utc) // 60:02d}:{int(anchor_utc) % 60:02d}"
        print(
            f"Session-transition Phase 0 study | {symbol} | {day_from}..{day_to}\n"
            f"broker = UTC{offset:+g} | entry {args.entry} broker ({anchor_hhmm} UTC) | "
            f"exit {args.exit} broker | signal 10 min | ATR({ATR_PERIOD}, M15)\n"
            f"M5 bars {len(m5)} | signal days {signal_days} | cost {COST:.3f} price/trade\n"
        )

        print(f"[1] Exit timing | anchor {anchor_hhmm} UTC | unfiltered, then filtered")
        tp_label = f"1.0/{args.rr:g}R"
        header = (
            f"{'exit':<7} {'0.75/0':>10} {'1.0/0':>10} {tp_label:>10}  |"
            f"{'filt 0.75/0':>18}{'filt 0.75/2R':>18}"
        )
        print(header)
        print("-" * len(header))
        for exit_hhmm in EXIT_TABLE:
            exit_minutes_row = minutes_of_day(exit_hhmm)
            row_pairs = list(
                zip(
                    entry_ts,
                    _day_epochs(day_from, day_to, exit_minutes_row - offset * 60),
                    strict=True,
                )
            )

            def run(sl_atr: float, rr: float, min_body: float, p=row_pairs):
                return _metrics(
                    _trades(
                        p,
                        m5_by_time,
                        atr_times,
                        atr_values,
                        min_body=min_body,
                        sl_atr=sl_atr,
                        rr=rr,
                    )
                )

            bare = run(0.75, 0.0, 0.0)
            wide = run(1.0, 0.0, 0.0)
            wide_tp = run(1.0, args.rr, 0.0)
            filt = run(0.75, 0.0, args.min_body)
            filt_tp = run(0.75, 2.0, args.min_body)
            print(
                f"{exit_hhmm:<7} {_r(bare['mean']):>10} {_r(wide['mean']):>10} "
                f"{_r(wide_tp['mean']):>10}  |{_r(filt['mean']):>12} (n={int(filt['n'])}/"
                f"{int(bare['n'])}){_r(filt_tp['mean']):>8} (n={int(filt_tp['n'])})"
            )
        print()

        print(
            f"[2] Body filter | anchor {anchor_hhmm} UTC | exit {args.exit} | sl=0.75 | rr=0\n"
            f"{'min_body':<9} {'trades':>6} {'mean':>9} {'2025':>9} {'2026':>9} {'t':>6}"
        )
        for floor in BODY_GRID:
            stats = _metrics(
                _trades(
                    pairs,
                    m5_by_time,
                    atr_times,
                    atr_values,
                    min_body=floor,
                    sl_atr=0.75,
                    rr=0.0,
                )
            )
            print(
                f"{floor:<9.1f} {int(stats['n']):>6} {_r(stats['mean']):>9} "
                f"{_r(stats['y2025']):>9} {_r(stats['y2026']):>9} {_t(stats['t']):>6}"
            )
        print()

        recommended = _metrics(
            _trades(
                pairs,
                m5_by_time,
                atr_times,
                atr_values,
                min_body=args.min_body,
                sl_atr=args.sl,
                rr=0.0,
            )
        )
        with_tp = _metrics(
            _trades(
                pairs,
                m5_by_time,
                atr_times,
                atr_values,
                min_body=args.min_body,
                sl_atr=args.sl,
                rr=args.rr,
            )
        )
        print(f"[3] Recommended variant | min_body={args.min_body:g} sl={args.sl:g} rr=0")
        print(f"    {_line(f'exit {args.exit}', recommended)}\n")
        print(f"[4] Same variant with rr={args.rr:g}")
        print(f"    {_line(f'exit {args.exit}', with_tp)}\n")

        hold_minutes = exit_minutes - entry_minutes
        filtered: list[tuple[float, float]] = []
        unfiltered: list[tuple[float, float]] = []
        for anchor in PLACEBO_ANCHORS:
            label = anchor / 60
            anchor_pairs = list(
                zip(
                    _day_epochs(day_from, day_to, anchor),
                    _day_epochs(day_from, day_to, anchor + hold_minutes),
                    strict=True,
                )
            )
            for target, floor in ((filtered, args.min_body), (unfiltered, 0.0)):
                stats = _metrics(
                    _trades(
                        anchor_pairs,
                        m5_by_time,
                        atr_times,
                        atr_values,
                        min_body=floor,
                        sl_atr=args.sl,
                        rr=0.0,
                    )
                )
                if stats["n"] > 0:
                    target.append((label, stats["mean"]))
        print(
            f"[5] Placebo | 26 half-hour anchors 03:00-15:30 UTC | sl={args.sl:g} rr=0 | "
            f"exit {args.exit}"
        )
        on_grid = any(abs(a - anchor_utc) < 0.5 for a in PLACEBO_ANCHORS)
        for tag, rows, floor in (
            ("filtered", filtered, args.min_body),
            ("unfiltered", unfiltered, 0.0),
        ):
            if not rows:
                print(f"    {tag:<10} min_body={floor:g}: no data")
                continue
            if not on_grid:
                print(f"    {tag:<10} {anchor_hhmm} UTC is not on the 30-min grid")
                continue
            best = max(rows, key=lambda row: row[1])
            best_hhmm = f"{int(best[0]):02d}:{round((best[0] % 1) * 60):02d}"
            mine = next((m for a, m in rows if abs(a * 60 - anchor_utc) < 0.5), math.nan)
            if math.isnan(mine):
                print(
                    f"    {tag:<10} min_body={floor:g}: {anchor_hhmm} UTC no trades, "
                    f"best {best_hhmm} UTC {_r(best[1])} over {len(rows)} ranked anchors"
                )
                continue
            rank = 1 + sum(1 for _, m in rows if m > mine)
            print(
                f"    {tag:<10} min_body={floor:g}: {anchor_hhmm} UTC ranks {rank}/"
                f"{len(rows)} ({_r(mine)}), best {best_hhmm} UTC {_r(best[1])}"
            )
        print()

        reverse = _metrics(
            _trades(
                pairs,
                m5_by_time,
                atr_times,
                atr_values,
                min_body=args.min_body,
                sl_atr=args.sl,
                rr=0.0,
                reverse=True,
            )
        )
        print(
            f"[6] Reverse (fade) signal | anchor {anchor_hhmm} UTC | min_body={args.min_body:g} "
            f"sl={args.sl:g} rr=0 | exit {args.exit}"
        )
        print(f"    n={int(reverse['n'])}  mean={_r(reverse['mean'])}\n")

        print(
            "caveat: 18 months, one symbol, modelled costs, filter selected on this data - "
            "forward test only."
        )
        return 0
    finally:
        await close_db(client)


def main() -> int:
    return asyncio.run(main_async(_parse_args()))


if __name__ == "__main__":
    sys.exit(main())
