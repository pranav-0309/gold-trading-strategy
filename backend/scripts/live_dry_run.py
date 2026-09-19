"""Phase 5 dry run: full live chain on stored bars with zero MT5 writes (plan §13.11).

Chain per M15 close: bar close → detector verdict (Phase 3 ``evaluate``
verbatim) → pipeline run id (stubbed, or real per ``--pipeline``/key
availability) → gate verdict (``orders.revalidate`` on a fresh snapshot) →
would-be ticket (``orders.place_order`` against a recording ``FakeBroker``).

Every printed step links ``bar → setup → run → gate → ticket-or-reason`` by
id, which is the §1 traceability verify in script form. Order placement is
replaced by the recorder: ``FakeBroker`` is in-memory only, so MT5 writes
are structurally zero — and the script refuses to run against anything that
is not a demo/fake broker (see :func:`_assert_safe_broker`).

Run from ``backend/``::

    uv run python scripts/live_dry_run.py [--windows 12] [--use-db] [--pipeline auto]

``--use-db`` reads the latest stored ``ticks_ohlc`` bars for the configured
gold symbol (seed via ``scripts/seed_recent_history.py``); without it the
script runs on deterministic fixture bars (safe mode: no Mongo, no MT5, no
keys). ``--pipeline auto`` (default) uses the real Phase 4 runner only when
``--use-db`` is given *and* ``OPENROUTER_API_KEY`` is set, otherwise the
deterministic stub; ``--pipeline stub`` always stubs.
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import asyncio
import os
import random
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.broker.base import Bar, SymbolSpec
from app.broker.fake import FakeBroker
from app.live.orders import (
    GateSnapshot,
    InMemoryOrderAudit,
    place_order,
)
from app.live.scheduler import build_order_proposal
from app.risk import engine as risk_engine
from app.risk.engine import TradeIdea
from app.settings import get_settings
from app.strategy.detector import Setup
from app.strategy.detector import evaluate as detect
from app.strategy.params import StrategyParams

# Script-side spec defaults for paper sizing (mirror run_pipeline_once.py; the
# live route resolves the spec from the broker instead).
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

PipelineMode = Literal["stub", "auto"]


@dataclass(frozen=True, slots=True)
class StubRun:
    """Deterministic pipeline verdict: run id → outcome → proposal-or-reason."""

    run_id: str
    outcome: Literal["trade", "pass", "veto"]
    reason: str | None
    proposal: dict[str, Any] | None


class DryRunBroker(FakeBroker):
    """Recording broker: fills enabled in-memory, MT5 writes structurally zero."""

    def __init__(self) -> None:
        super().__init__()
        self.order_rejection = None


def _assert_safe_broker(broker: object, mode: str) -> DryRunBroker:
    """Refuse anything that is not a demo/fake broker (plan §13 guard)."""
    if mode not in ("fake", "demo"):
        raise SystemExit(f"Refusing: broker mode {mode!r} is not demo/fake.")
    if not isinstance(broker, FakeBroker):
        raise SystemExit("Refusing: live_dry_run only runs against FakeBroker (zero MT5 writes).")
    settings = get_settings()
    server = f"{settings.mt5_server or ''} {os.environ.get('MT5_SERVER', '')}".lower()
    if "demo" not in server and any(k in server for k in ("real", "live", "prod")):
        raise SystemExit(
            f"Refusing: configured server {server.strip()!r} looks like a live account."
        )
    assert isinstance(broker, DryRunBroker)
    return broker


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--windows", type=int, default=12, help="M15 closes to chain (default: 12)."
    )
    parser.add_argument("--equity", type=float, default=100_000.0, help="Paper equity for sizing.")
    parser.add_argument("--symbol", default=None, help="Gold symbol (default: configured).")
    parser.add_argument(
        "--broker", default="fake", help="Only 'fake'/'demo' (guard refuses the rest)."
    )
    parser.add_argument(
        "--pipeline",
        default="auto",
        choices=("stub", "auto"),
        help="'stub' always stubs; 'auto' uses the real runner with --use-db + key.",
    )
    parser.add_argument(
        "--use-db", action="store_true", help="Read stored ticks_ohlc bars (else fixture)."
    )
    parser.add_argument(
        "--production-gates",
        action="store_true",
        help="Build the GateSnapshot with config=None, mirroring production "
        "_trade_fn (engine defaults) instead of DEFAULT_RISK_CONFIG.",
    )
    return parser.parse_args()


def _fixture_m15(*, seed: int) -> list[Bar]:
    """One deterministic M15 process: chop, then a rally into a round-number trigger.

    The tail repeats (+0.9, +0.9, -1.3) so RSI(14) settles mid-zone, and the
    whole series is shifted so the last close lands on ``FIXTURE_ROUND``,
    which the final bar confirms with a bullish rejection candle. The rally
    tail also lifts the H4 EMA bias long on the final windows.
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


def _stub_pipeline(
    setup: Setup | None, *, equity: float, spec: SymbolSpec, now: datetime, config: Any
) -> StubRun:
    """Deterministic verdict: setup → sized trade/veto, silence → pass (no spend)."""
    run_id = uuid4().hex
    if setup is None:
        return StubRun(run_id=run_id, outcome="pass", reason="no-setup", proposal=None)
    sl_dist = risk_engine.sl_distance_from_atr(setup.atr_at_trigger, config)
    sizing = risk_engine.evaluate(
        TradeIdea(sl_distance=sl_dist, price=setup.trigger_price, direction=setup.direction),
        equity=equity,
        config=config,
        spec=spec,
        now=now,
        day_baseline=equity,
        peak_equity=equity,
        positions=(),
        specs={spec.symbol: spec},
        paused=False,
        blocked_windows=(),
    )
    if sizing.veto is not None:
        return StubRun(
            run_id=run_id, outcome="veto", reason=f"risk-{sizing.veto.gate}", proposal=None
        )
    entry = setup.trigger_price
    tp_dist = risk_engine.tp_distance(sl_dist, config)
    if setup.direction == "long":
        sl, tp = entry - sl_dist, entry + tp_dist
    else:
        sl, tp = entry + sl_dist, entry - tp_dist
    return StubRun(
        run_id=run_id,
        outcome="trade",
        reason="stub-trade",
        proposal={
            "direction": setup.direction,
            "entry": entry,
            "sl": sl,
            "tp": tp,
            "lots": sizing.lots,
        },
    )


async def _load_stored(symbol: str) -> tuple[list[Bar], list[Bar], list[Bar]]:
    """Return the latest stored (M15, H1, H4) bars, oldest first."""
    from app.db.client import close_db, connect_db, get_database
    from app.db.repositories import OhlcRepository

    settings = get_settings()
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        ohlc = OhlcRepository(db)
        m15 = await ohlc.get_latest(symbol, "M15", 500)
        h1 = await ohlc.get_latest(symbol, "H1", 200)
        h4 = await ohlc.get_latest(symbol, "H4", 100)
        return (m15, h1, h4)
    finally:
        await close_db(client)


async def _real_pipeline(
    setup: Setup, h4: list[Bar], h1: list[Bar], m15: list[Bar], *, symbol: str, equity: float
) -> StubRun | None:
    """Try one real Phase 4 run; return None when keys/DB make it unavailable."""
    from app.agents.state import BarBundle, SetupBundle
    from app.db.client import close_db, connect_db, get_database
    from app.db.repositories import (
        ConfigRepository,
        ConfigVersionRepository,
        OhlcRepository,
        RuntimeStateRepository,
    )
    from app.services.config_service import ConfigService
    from app.services.pipeline import run_pipeline_for_setup
    from app.services.runtime_state import RuntimeStateService

    settings = get_settings()
    if (getattr(settings, "ai_gateway_api_key", None) or settings.openrouter_api_key) is None:
        return None
    trigger_ms = m15[-1].time * 1000
    bias = "bullish" if setup.bias == "long" else "bearish"
    bundle = SetupBundle(
        description="live-dry-run",
        timeframe="M15",
        bias=bias,  # type: ignore[arg-type]
        direction=setup.direction,
        trigger_price=setup.trigger_price,
        atr=setup.atr_at_trigger,
        trigger_time_ms=trigger_ms,
        reason_codes=setup.reasons,
    )
    bars = BarBundle(h4=tuple(h4), h1=tuple(h1), m15=tuple(m15))
    spec = SymbolSpec(symbol=symbol, visible=True, **SPEC_DEFAULTS)  # type: ignore[arg-type]
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        ohlc = OhlcRepository(db)
        config = ConfigService(ConfigRepository(db), ConfigVersionRepository(db))
        runtime = RuntimeStateService(RuntimeStateRepository(db))
        summary = await run_pipeline_for_setup(
            bundle,
            bars,
            reason="dry-run",
            db=db,
            ohlc=ohlc,
            equity=equity,
            spec=spec,
            config_service=config,
            runtime=runtime,
            settings=settings,
        )
    finally:
        await close_db(client)
    proposal = dict(summary.proposal) if isinstance(summary.proposal, dict) else None
    outcome = summary.outcome if summary.outcome in ("trade", "pass", "veto") else "veto"
    return StubRun(run_id=summary.run_id, outcome=outcome, reason=summary.reason, proposal=proposal)


async def _main() -> int:
    args = _parse_args()
    if args.windows < 1:
        raise SystemExit("--windows must be >= 1.")
    settings = get_settings()
    symbol = args.symbol or settings.mt5_symbol_gold
    broker = _assert_safe_broker(DryRunBroker(), args.broker)
    spec = SymbolSpec(symbol=symbol, visible=True, **SPEC_DEFAULTS)  # type: ignore[arg-type]
    params = StrategyParams()

    if args.use_db:
        m15, h1, h4 = await _load_stored(symbol)
        source = f"stored ticks_ohlc ({len(m15)}/{len(h1)}/{len(h4)} M15/H1/H4)"
    else:
        m15 = _fixture_m15(seed=7)
        h1 = _aggregate(m15, 4)
        h4 = _aggregate(m15, 16)
        source = "fixture bars (safe mode: no Mongo, no MT5, no keys)"
    if not m15 or not h1 or not h4:
        print(f"NO_BARS: {source} holds no usable history for {symbol}.")
        return 2

    from app.db.models import DEFAULT_RISK_CONFIG

    config = DEFAULT_RISK_CONFIG
    # Production _trade_fn builds GateSnapshot(config=None) so the engine
    # falls back to its hardcoded defaults; the dry run defaults to the
    # operator-facing DEFAULT_RISK_CONFIG unless --production-gates is given.
    gate_config = None if args.production_gates else config
    audit = InMemoryOrderAudit()
    use_real = (
        args.pipeline == "auto"
        and args.use_db
        and (getattr(settings, "ai_gateway_api_key", None) or settings.openrouter_api_key)
        is not None
    )
    print(f"dry-run on {symbol} via {source}")
    pipeline = "real (key present)" if use_real else "stub"
    print(f"pipeline: {pipeline} | broker: fake-recorder (MT5 writes: 0)")
    print(
        "gates: production-defaults (config=None)"
        if args.production_gates
        else "gates: DEFAULT_RISK_CONFIG"
    )

    need_m15 = max(params.rsi_period + 1, params.atr_period)
    start = max(0, len(m15) - args.windows)
    counts = {"trade-filled": 0, "vetoed": 0, "no-setup": 0}
    chained = 0
    for index in range(max(start, need_m15 - 1), len(m15)):
        trigger = m15[index]
        h4w = [b for b in h4 if b.time <= trigger.time]
        h1w = [b for b in h1 if b.time <= trigger.time]
        m15w = m15[: index + 1]
        result = detect(h4w, h1w, m15w, params)
        stamp = datetime.fromtimestamp(trigger.time, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        if result.setup is None:
            print(f"bar {stamp} detector=no-setup({'|'.join(result.reasons) or 'no-reason'})")
            counts["no-setup"] += 1
            chained += 1
            continue
        setup = result.setup
        setup_id = f"M15@{trigger.time * 1000}"
        run: StubRun | None = None
        if use_real:
            try:
                run = await _real_pipeline(setup, h4w, h1w, m15w, symbol=symbol, equity=args.equity)
            except Exception as exc:  # real path is best-effort; stub keeps the chain auditable
                print(f"  real pipeline failed ({exc}); falling back to stub for {setup_id}")
        if run is None:
            now = datetime.fromtimestamp(trigger.time, tz=UTC)
            run = _stub_pipeline(setup, equity=args.equity, spec=spec, now=now, config=config)
        short_run = run.run_id[:12]
        if run.outcome != "trade" or run.proposal is None:
            print(
                f"bar {stamp} detector=setup-{setup.direction} setup={setup_id} "
                f"run={short_run} gate={run.reason}"
            )
            counts["vetoed"] += 1
            chained += 1
            continue
        proposal = build_order_proposal(
            symbol=symbol,
            setup_id=setup_id,
            run_id=run.run_id,
            proposal=run.proposal,
            session="dry-run",
        )
        if proposal is None:
            print(f"bar {stamp} setup={setup_id} run={short_run} gate=trade-no-proposal")
            counts["vetoed"] += 1
            chained += 1
            continue
        gates = GateSnapshot(
            equity=args.equity,
            spec=spec,
            now=datetime.fromtimestamp(trigger.time, tz=UTC),
            config=gate_config,
        )
        sizing = risk_engine.evaluate(
            TradeIdea(
                sl_distance=abs(proposal.entry - proposal.sl),
                price=trigger.close,
                direction=proposal.direction,
            ),
            equity=args.equity,
            config=gate_config,
            spec=spec,
            now=gates.now,
            day_baseline=args.equity,
            peak_equity=args.equity,
            positions=(),
            specs={symbol: spec},
            paused=False,
            blocked_windows=(),
        )
        gate_verdict = "pass" if sizing.veto is None else f"veto-{sizing.veto.gate}"
        outcome = await place_order(
            proposal, broker=broker, current_price=trigger.close, gates=gates, audit=audit
        )
        ticket = (
            f"ticket={outcome.ticket}" if outcome.ticket is not None else f"reason={outcome.reason}"
        )
        print(
            f"bar {stamp} detector=setup-{setup.direction} setup={setup_id} "
            f"run={short_run} gate={gate_verdict} would-be-{outcome.status} {ticket}"
        )
        if outcome.status == "filled":
            counts["trade-filled"] += 1
        else:
            counts["vetoed"] += 1
        chained += 1

    print(
        f"chained={chained} filled={counts['trade-filled']} "
        f"vetoed={counts['vetoed']} silent={counts['no-setup']}"
    )
    print(f"recorder orders_sent={len(broker.orders_sent)} MT5 writes=0 guard=fake-only PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
