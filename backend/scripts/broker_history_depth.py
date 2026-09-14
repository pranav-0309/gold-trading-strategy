"""Phase 0 verification: pull maximum available XAU/USD history depth from MT5.

Connects to the MT5 terminal (must be running and logged in), then pages
backwards through bar history for XAU/USD on M15/H1/H4 (terminal MaxBars caps
single requests, so we walk from the newest bar to the oldest available one)
and prints the date range for each timeframe. Informs all later backtesting.
"""

import sys
from datetime import UTC, datetime

import MetaTrader5 as mt5  # noqa: N813
from mt5_session import mt5_session

SYMBOL = "XAUUSD-VIP"
TIMEFRAMES = [
    ("M15", mt5.TIMEFRAME_M15),
    ("H1", mt5.TIMEFRAME_H1),
    ("H4", mt5.TIMEFRAME_H4),
]
# Terminal MaxBars (100k in config) caps single requests; page in chunks below it.
PAGE_SIZE = 50_000
# Pages are requested by (start_pos, count); walk until a page comes back short.
MAX_PAGES = 100


def measure_depth(tf_name: str, tf_const: int) -> None:
    first_time: int | None = None
    last_time: int | None = None
    total = 0
    start_pos = 0
    for _ in range(MAX_PAGES):
        rates = mt5.copy_rates_from_pos(SYMBOL, tf_const, start_pos, PAGE_SIZE)
        if rates is None or len(rates) == 0:
            break
        if first_time is None:
            last_time = int(rates["time"][-1])
        first_time = int(rates["time"][0])
        total += len(rates)
        if len(rates) < PAGE_SIZE:
            break
        start_pos += PAGE_SIZE
    if first_time is None or last_time is None:
        print(f"{tf_name}: FAILED (error {mt5.last_error()})")
        return
    start = datetime.fromtimestamp(first_time, tz=UTC)
    end = datetime.fromtimestamp(last_time, tz=UTC)
    span = end - start
    print(
        f"{tf_name}: {total:,} bars | {start:%Y-%m-%d %H:%M} -> {end:%Y-%m-%d %H:%M} UTC"
        f" | span {span.days // 365}y {(span.days % 365) // 30}mo"
    )


def main() -> int:
    with mt5_session() as _:
        symbol_info = mt5.symbol_info(SYMBOL)
        if symbol_info is None:
            print(f"Symbol {SYMBOL} not found. Error: {mt5.last_error()}")
            return 1
        print(f"Symbol: {SYMBOL} | digits={symbol_info.digits} | point={symbol_info.point}")
        if not symbol_info.visible and not mt5.symbol_select(SYMBOL, True):
            print(f"Could not select {SYMBOL} in Market Watch: {mt5.last_error()}")
            return 1
        print(
            f"Paging backwards in {PAGE_SIZE:,}-bar chunks (terminal MaxBars caps single "
            f"requests)\n"
        )
        for name, const in TIMEFRAMES:
            measure_depth(name, const)
    return 0


if __name__ == "__main__":
    sys.exit(main())
