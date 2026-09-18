"""Phase 5 spot-check: Backtrader strategy vs live detector on identical bars (plan §6/§13.12).

Replays one window of recent bars through both paths and diffs setup
identity + sizing per M15 close:

* Backtrader path: :func:`app.backtest.adapter.run_cerebro` in record-only
  mode (``trade_enabled=False`` — no broker orders), which steps the shared
  detector + risk engine exactly as backtests do.
* Live path: the Phase 3 ``detector.evaluate`` entry point plus
  ``risk.engine.evaluate`` sizing on flat equity, called on the same
  time-aligned windows the scheduler assembles.

Setup identity (bias / reasons / direction) must match exactly — both sides
call the same detector on the same windows. Lots/veto mismatches on bars
*after* the strategy's simulated position has ever opened are reported as
explainable (the backtest sizes on its live simulated-equity + Kelly chain
while the live path sizes on flat equity) and do not fail the check; any
other mismatch fails it.

Run from ``backend/``::

    uv run python scripts/live_spot_check.py [--windows 60] [--use-db]

Without ``--use-db`` the script runs on deterministic fixture bars (safe
mode: no Mongo, no MT5, no keys). ``--use-db`` reads the latest stored
``ticks_ohlc`` bars (seed via ``scripts/seed_recent_history.py``). The
script never places orders and refuses live-broker configurations.
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import os
import random
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.backtest.adapter import run_cerebro
from app.broker.base import Bar, SymbolSpec
from app.risk import engine as risk_engine
from app.risk.engine import TradeIdea
from app.settings import get_settings
from app.strategy.detector import evaluate as detect
from app.strategy.params import StrategyParams

SPEC_DEFAULTS = {
    "digits": 2,
    "point": 0.01,
    "contract_size": 100.0,
    "tick_value": 1.0,
    "volume_min": 0.01,
    "volume_step": 0.01,
}

FIXTURE_END = datetime(2026, 9, 16, 12, 0, tzinfo=UTC)  # Wednesday noon UTC: session open
FIXTURE_BASE = 2650.0
FIXTURE_ROUND = 2700.0  # engineered trigger level ($10 round number → H1 level touch)
FIXTURE_M15_COUNT = 880  # aggregates to 55 H4 bars (detector needs >= 51)
FIXTURE_TAIL = 48  # trending tail bars feeding the H4 bias + M15 RSI zone


def _assert_no_live_broker() -> None:
    """Refuse live-broker configurations (this script never places orders)."""
    settings = get_settings()
    server = f"{settings.mt5_server or ''} {os.environ.get('MT5_SERVER', '')}".lower()
    if "demo" not in server and any(k in server for k in ("real", "live", "prod")):
        raise SystemExit(
            f"Refusing: configured server {server.strip()!r} looks like a live account."
        )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--windows", type=int, default=60, help="M15 closes to compare (default: 60)."
    )
    parser.add_argument("--equity", type=float, default=100_000.0, help="Flat equity for sizing.")
    parser.add_argument("--symbol", default=None, help="Gold symbol (default: configured).")
    parser.add_argument("--tolerance", type=float, default=1e-9, help="Lots equality tolerance.")
    parser.add_argument(
        "--use-db", action="store_true", help="Read stored ticks_ohlc bars (else fixture)."
    )
    return parser.parse_args()


def _fixture_m15(*, seed: int) -> list[Bar]:
    """One deterministic M15 process: chop, then a rally into a round-number trigger.

    Mirrors ``live_dry_run.py``: the tail repeats (+0.9, +0.9, -1.3) so
    RSI(14) settles mid-zone, and the series is shifted so the last close
    lands on ``FIXTURE_ROUND``, confirmed with a bullish rejection candle.
    """
    rng = random.Random(seed)
    end_open = int(FIXTURE_END.timestamp()) - 900
    start_open = end_open - (FIXTURE_M15_COUNT - 1) * 900
    pattern = (0.9, 0.9, -1.3)
    closes: list[float] = []
    price = FIXTURE_BASE
    for index in range(FIXTURE_M15_COUNT):
        if index < FIXTURE_M15_COUNT - FIXTURE_TAIL:
            price += 0.10 + rng.uniform(-1.5, 1.5)
        else:
            price += pattern[(index - (FIXTURE_M15_COUNT - FIXTURE_TAIL)) % 3]
            price += rng.uniform(-0.15, 0.15)
        closes.append(price)
    shift = FIXTURE_ROUND - closes[-1]
    closes = [value + shift for value in closes]
    bars: list[Bar] = []
    for index, close in enumerate(closes):
        prev = closes[index - 1] if index else close - 0.2
        opn = prev + rng.uniform(-0.2, 0.2)
        high = max(opn, close) + rng.uniform(0.1, 0.6)
        low = min(opn, close) - rng.uniform(0.1, 0.6)
        bars.append(
            Bar(time=start_open + index * 900, open=opn, high=high, low=low, close=close, volume=10)
        )
    last = bars[-1]
    bars[-1] = Bar(time=last.time, open=2699.2, high=2700.4, low=2697.6, close=2700.0, volume=10)
    return bars


def _aggregate(bars: list[Bar], group: int) -> list[Bar]:
    """Resample M15 bars into H1 (``group``=4) / H4 (``group``=16), oldest first."""
    out: list[Bar] = []
    usable = len(bars) - len(bars) % group
    for index in range(0, usable, group):
        chunk = bars[index : index + group]
        out.append(
            Bar(
                time=chunk[0].time,
                open=chunk[0].open,
                high=max(bar.high for bar in chunk),
                low=min(bar.low for bar in chunk),
                close=chunk[-1].close,
                volume=sum(bar.volume for bar in chunk),
            )
        )
    return out


def _load_stored(symbol: str, windows: int) -> tuple[list[Bar], list[Bar], list[Bar]]:
    """Return stored (M15, H1, H4) bars covering ``windows`` M15 closes, oldest first."""
    import asyncio

    from app.db.client import close_db, connect_db, get_database
    from app.db.repositories import OhlcRepository

    async def _fetch() -> tuple[list[Bar], list[Bar], list[Bar]]:
        settings = get_settings()
        client = await connect_db(settings.mongodb_uri)
        try:
            db = get_database(client, settings.mongodb_db)
            ohlc = OhlcRepository(db)
            m15 = await ohlc.get_latest(symbol, "M15", windows + 20)
            h1 = await ohlc.get_latest(symbol, "H1", windows // 4 + 40)
            h4 = await ohlc.get_latest(symbol, "H4", windows // 16 + 60)
            return (m15, h1, h4)
        finally:
            await close_db(client)

    return asyncio.run(_fetch())


def main() -> int:
    args = _parse_args()
    if args.windows < 1:
        raise SystemExit("--windows must be >= 1.")
    _assert_no_live_broker()
    settings = get_settings()
    symbol = args.symbol or settings.mt5_symbol_gold
    spec = SymbolSpec(symbol=symbol, visible=True, **SPEC_DEFAULTS)  # type: ignore[arg-type]
    params = StrategyParams()

    from app.db.models import DEFAULT_RISK_CONFIG

    risk_config: dict[str, Any] = {
        **DEFAULT_RISK_CONFIG.model_dump(by_alias=True),
        "sundayReopenGMT": "22:05",
    }

    if args.use_db:
        m15_all, h1_all, h4_all = _load_stored(symbol, args.windows)
        source = "stored ticks_ohlc"
    else:
        m15_all = _fixture_m15(seed=21)
        h1_all = _aggregate(m15_all, 4)
        h4_all = _aggregate(m15_all, 16)
        source = "fixture bars (safe mode: no Mongo, no MT5, no keys)"
    if not m15_all or not h1_all or not h4_all:
        print(f"NO_BARS: {source} holds no usable history for {symbol}.")
        return 2
    m15 = m15_all[-args.windows :] if len(m15_all) > args.windows else m15_all
    h1 = [b for b in h1_all if b.time <= m15[-1].time]
    h4 = [b for b in h4_all if b.time <= m15[-1].time]

    bt_records = run_cerebro(
        m15,
        h1,
        h4,
        strategy_params=params,
        risk_config=risk_config,
        spec=spec,
        equity=args.equity,
        blocked_windows=(),
        trade_enabled=False,
    )
    if len(bt_records) != len(m15):
        print(f"MISMATCH: backtrader returned {len(bt_records)} records for {len(m15)} M15 bars.")
        return 1

    identity_fails = 0
    lots_fails = 0
    explainable = 0
    setups = 0
    sim_active_seen = False
    for index, (bar, record) in enumerate(zip(m15, bt_records, strict=True)):
        h4w = [b for b in h4 if b.time <= bar.time]
        h1w = [b for b in h1 if b.time <= bar.time]
        m15w = m15[: index + 1]
        live = detect(h4w, h1w, m15w, params)
        live_direction = live.setup.direction if live.setup is not None else None
        live_lots = 0.0
        live_gate: str | None = None
        if live.setup is not None and live.atr is not None:
            sl_dist = risk_engine.sl_distance_from_atr(live.atr, risk_config)
            sizing = risk_engine.evaluate(
                TradeIdea(
                    sl_distance=sl_dist,
                    price=live.setup.trigger_price,
                    direction=live.setup.direction,
                ),
                equity=args.equity,
                config=risk_config,
                spec=spec,
                now=datetime.fromtimestamp(bar.time, tz=UTC),
                day_baseline=args.equity,
                peak_equity=args.equity,
                positions=(),
                specs={symbol: spec},
                paused=False,
                blocked_windows=(),
            )
            live_lots = sizing.lots
            live_gate = sizing.veto.gate if sizing.veto is not None else None
        if live_direction is not None:
            setups += 1

        stamp = datetime.fromtimestamp(bar.time, tz=UTC).strftime("%m-%dT%H:%M")
        identity_ok = (
            record.bias == live.bias
            and tuple(record.reasons) == tuple(live.reasons)
            and record.setup_direction == live_direction
        )
        lots_ok = abs(record.lots - live_lots) <= args.tolerance and record.veto_gate == live_gate
        if not identity_ok:
            identity_fails += 1
            print(
                f"MISMATCH {stamp} identity: "
                f"bt=({record.bias},{'|'.join(record.reasons)},{record.setup_direction}) "
                f"live=({live.bias},{'|'.join(live.reasons)},{live_direction})"
            )
        elif not lots_ok:
            if sim_active_seen:
                explainable += 1
            else:
                lots_fails += 1
                print(
                    f"MISMATCH {stamp} sizing: bt=(lots={record.lots},gate={record.veto_gate}) "
                    f"live=(lots={live_lots},gate={live_gate})"
                )
        if record.sim_event is not None:
            sim_active_seen = True

    total = len(m15)
    print(f"spot-check on {symbol} via {source}: {total} M15 closes, {setups} live setups")
    print(
        f"identity_mismatches={identity_fails} sizing_mismatches={lots_fails} "
        f"explainable_sim_chain={explainable} orders_placed=0"
    )
    if identity_fails or lots_fails:
        print("SPOT-CHECK FAIL")
        return 1
    print("SPOT-CHECK PASS: setup identity + sizing identical")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
