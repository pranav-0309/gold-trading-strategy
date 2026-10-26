"""Unit tests for the pure bar aggregator."""

import subprocess
import sys
import time
from pathlib import Path

from app.broker.base import Bar, TickData
from app.broker.fake import FakeBroker
from app.market.aggregator import BarAggregator
from app.market.bar_warmup import warm_up

SYMBOL = "XAUUSD-VIP"
BASE = 1_700_000_040_000  # Unix ms, aligned to an M1 bucket boundary


def tick(epoch_ms: int, bid: float, ask: float = 0.0, symbol: str = SYMBOL) -> TickData:
    return TickData(symbol=symbol, epoch_ms=epoch_ms, bid=bid, ask=ask or bid + 0.5)


def bar(t: int, o: float, h: float, low: float, c: float, v: int = 1) -> Bar:
    return Bar(time=t, open=o, high=h, low=low, close=c, volume=v)


def closed(agg: BarAggregator, t: TickData) -> dict[str, Bar]:
    return {cb.timeframe: cb.bar for cb in agg.add_tick(t)}


def test_first_tick_returns_empty_and_opens_forming() -> None:
    agg = BarAggregator()
    assert agg.add_tick(tick(BASE, 2000.0)) == []
    forming = agg.forming(SYMBOL, "M1")
    assert forming is not None
    assert forming.open == 2000.0


def test_m1_ohlcv_from_ticks() -> None:
    agg = BarAggregator()
    agg.add_tick(tick(BASE, 2000.0))
    agg.add_tick(tick(BASE + 1_000, 2010.0))
    agg.add_tick(tick(BASE + 2_000, 1990.0))
    forming = agg.forming(SYMBOL, "M1")
    assert forming == bar(BASE // 1000, 2000.0, 2010.0, 1990.0, 1990.0, 3)


def test_m1_bucket_alignment() -> None:
    agg = BarAggregator()
    agg.add_tick(tick(BASE + 37_000, 2000.0))
    forming = agg.forming(SYMBOL, "M1")
    assert forming is not None
    assert forming.time == (BASE // 1000) // 60 * 60


def test_m1_rollover_on_boundary_cross() -> None:
    agg = BarAggregator()
    agg.add_tick(tick(BASE, 2000.0))
    bars = closed(agg, tick(BASE + 60_000, 2001.0))
    assert "M1" in bars
    assert bars["M1"] == bar(BASE // 1000, 2000.0, 2000.0, 2000.0, 2000.0, 1)


def test_m5_rollover_aggregates_ticks() -> None:
    agg = BarAggregator()
    start = BASE // 1000 // 300 * 300
    agg.add_tick(tick(start * 1000, 2000.0))
    for i in range(1, 5):
        agg.add_tick(tick((start + i * 60) * 1000, 2000.0 + i))
    bars = closed(agg, tick((start + 300) * 1000, 2100.0))
    assert "M5" in bars
    m5 = bars["M5"]
    assert m5.time == start
    assert m5.open == 2000.0
    assert m5.high == 2004.0
    assert m5.close == 2004.0
    assert m5.volume == 5


def test_m15_rollover_boundaries() -> None:
    agg = BarAggregator()
    start = BASE // 1000 // 900 * 900
    agg.add_tick(tick(start * 1000, 2000.0))
    bars = closed(agg, tick((start + 900) * 1000, 2005.0))
    assert "M15" in bars
    assert bars["M15"] == bar(start, 2000.0, 2000.0, 2000.0, 2000.0, 1)


def test_h1_rollover_aggregates_ticks() -> None:
    agg = BarAggregator()
    start = BASE // 1000 // 3600 * 3600
    agg.add_tick(tick(start * 1000, 2000.0))
    agg.add_tick(tick((start + 60) * 1000, 2010.0))
    bars = closed(agg, tick((start + 3600) * 1000, 2005.0))
    assert "H1" in bars
    h1 = bars["H1"]
    assert h1.time == start
    assert h1.open == 2000.0
    assert h1.high == 2010.0
    assert h1.close == 2010.0
    assert h1.volume == 2


def test_h4_is_never_emitted() -> None:
    """MT5 owns H4 (server-anchored grid); the aggregator must not emit a rival one."""
    agg = BarAggregator()
    start = BASE // 1000 // 14400 * 14400
    agg.add_tick(tick(start * 1000, 2000.0))
    bars = closed(agg, tick((start + 14400) * 1000, 2005.0))
    assert "H4" not in bars
    assert agg.forming(SYMBOL, "H4") is None
    assert agg.last_completed(SYMBOL, "H4") is None


def test_cascade_closes_nested_buckets_in_order() -> None:
    agg = BarAggregator()
    start = BASE // 1000 // 3600 * 3600
    agg.add_tick(tick(start * 1000, 2000.0))
    agg.add_tick(tick((start + 60) * 1000, 2001.0))
    bars = agg.add_tick(tick((start + 3600) * 1000, 2005.0))
    order = [cb.timeframe for cb in bars]
    assert order == sorted(order, key=["M1", "M5", "M15", "H1", "H4"].index)
    assert "M1" in order
    assert "H1" in order


def test_forming_higher_timeframe_tracks_every_tick() -> None:
    """The forming M5/M15/H1/H4 bars must move with the live quote, not the M1 clock.

    Regression for the frozen chart candle: higher timeframes used to be derived
    from *completed* M1 bars, so the live bar refreshed once a minute and jumped.
    Folding every tick keeps it gliding with the price.
    """
    agg = BarAggregator()
    start = BASE // 1000 // 300 * 300
    agg.add_tick(tick(start * 1000, 2000.0))
    agg.add_tick(tick((start + 1) * 1000, 2005.0))  # same M1 bucket: no M1 close
    m5 = agg.forming(SYMBOL, "M5")
    assert m5 is not None
    assert (m5.high, m5.low, m5.close, m5.volume) == (2005.0, 2000.0, 2005.0, 2)
    agg.add_tick(tick((start + 2) * 1000, 1998.0))
    m5 = agg.forming(SYMBOL, "M5")
    assert m5 is not None
    assert (m5.high, m5.low, m5.close, m5.volume) == (2005.0, 1998.0, 1998.0, 3)
    m15 = agg.forming(SYMBOL, "M15")
    assert m15 is not None
    assert m15.close == 1998.0


def test_weekend_gap_skips_empty_buckets() -> None:
    agg = BarAggregator()
    friday = BASE // 1000 // 60 * 60
    agg.add_tick(tick(friday * 1000, 2000.0))
    sunday = friday + 60 * 60 * 48
    bars = agg.add_tick(tick(sunday * 1000, 2001.0))
    assert len([cb for cb in bars if cb.timeframe == "M1"]) == 1
    assert agg.forming(SYMBOL, "M1") is not None
    assert agg.forming(SYMBOL, "M1").time == sunday // 60 * 60


def test_no_ticks_emits_nothing() -> None:
    agg = BarAggregator()
    agg.add_tick(tick(BASE, 2000.0))
    before = agg.forming(SYMBOL, "M1")
    assert agg.forming(SYMBOL, "M1") == before
    assert agg.last_completed(SYMBOL, "M1") is None


def test_out_of_order_tick_discarded() -> None:
    agg = BarAggregator()
    agg.add_tick(tick(BASE, 2000.0))
    agg.add_tick(tick(BASE + 60_000, 2005.0))
    volume_before = agg.forming(SYMBOL, "M1").volume
    stale = BASE - 120_000
    assert agg.add_tick(tick(stale, 1000.0)) == []
    assert agg.discarded_ticks == 1
    assert agg.forming(SYMBOL, "M1").volume == volume_before


def test_forming_and_last_completed_none_before_data() -> None:
    agg = BarAggregator()
    assert agg.forming(SYMBOL, "M1") is None
    assert agg.last_completed(SYMBOL, "M1") is None


def test_seed_forming_in_bucket_returns_true() -> None:
    agg = BarAggregator()
    agg.add_tick(tick(BASE, 2000.0))
    bucket = BASE // 1000 // 60 * 60
    seeded = bar(bucket, 1999.0, 2001.0, 1998.0, 2000.0, 8)
    assert agg.seed_forming(SYMBOL, "M1", seeded) is True
    assert agg.forming(SYMBOL, "M1") == seeded


def test_seed_forming_stale_bucket_returns_false() -> None:
    agg = BarAggregator()
    agg.add_tick(tick(BASE, 2000.0))
    before = agg.forming(SYMBOL, "M1")
    stale = bar(BASE // 1000 - 3600, 1.0, 1.0, 1.0, 1.0)
    assert agg.seed_forming(SYMBOL, "M1", stale) is False
    assert agg.forming(SYMBOL, "M1") == before


def test_seed_forming_installs_when_none_exists() -> None:
    """A fresh aggregator (restart) must accept a seeded forming bar."""
    agg = BarAggregator()
    bucket = BASE // 1000 // 60 * 60
    seeded = bar(bucket, 1999.0, 2001.0, 1998.0, 2000.0, 8)
    assert agg.seed_forming(SYMBOL, "M1", seeded) is True
    assert agg.forming(SYMBOL, "M1") == seeded
    # A subsequent in-bucket tick must CONTINUE the seeded bar, not restart it.
    agg.add_tick(tick(bucket * 1000 + 1_000, 2010.0))
    continued = agg.forming(SYMBOL, "M1")
    assert continued is not None
    assert continued.time == seeded.time
    assert continued.open == 1999.0
    assert continued.volume == 9


async def test_warm_up_seeds_forming_bar_after_restart() -> None:
    """warm_up must leave a usable forming M1 bar on a fresh aggregator."""
    now_min = (int(time.time()) // 60) * 60
    m1_bars = [
        bar(now_min - (69 - i) * 60, 2000.0 + i, 2001.0 + i, 1999.0 + i, 2000.5 + i, 3)
        for i in range(70)
    ]
    fb = FakeBroker()
    fb.rates["M1"] = m1_bars
    agg = BarAggregator()

    counts = await warm_up(agg, fb, SYMBOL)

    assert counts
    forming = agg.forming(SYMBOL, "M1")
    assert forming is not None
    assert forming.time == m1_bars[-1].time
    assert agg.last_completed(SYMBOL, "M1") == m1_bars[-2]


def test_seed_completed_sets_last_completed_and_symbols() -> None:
    agg = BarAggregator()
    b1 = bar(1_000_000, 1.0, 2.0, 0.5, 1.5)
    b2 = bar(1_000_060, 1.5, 2.5, 1.0, 2.0)
    agg.seed_completed(SYMBOL, "M1", [b2, b1])
    assert agg.last_completed(SYMBOL, "M1") == b2
    assert SYMBOL in agg.symbols()


def test_two_symbols_isolated() -> None:
    agg = BarAggregator()
    agg.add_tick(tick(BASE, 2000.0, symbol="XAUUSD-VIP"))
    agg.add_tick(tick(BASE, 100.0, symbol="USDX."))
    assert agg.forming("XAUUSD-VIP", "M1").close == 2000.0
    assert agg.forming("USDX.", "M1").close == 100.0


def test_ms_to_second_boundary() -> None:
    agg = BarAggregator()
    bucket = BASE // 1000 // 60 * 60
    agg.add_tick(tick(bucket * 1000 - 1, 1999.0))
    assert agg.forming(SYMBOL, "M1").time == bucket - 60
    agg.add_tick(tick(BASE, 2000.0))
    assert agg.forming(SYMBOL, "M1").time == bucket


def test_module_is_pure() -> None:
    # pytest itself imports pymongo via its plugin stack, so check in a clean
    # interpreter that importing the aggregator pulls in no broker/db deps.
    backend = Path(__file__).resolve().parents[1]
    code = (
        "import sys; import app.market.aggregator; "
        "assert 'MetaTrader5' not in sys.modules; "
        "assert 'pymongo' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=backend, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
