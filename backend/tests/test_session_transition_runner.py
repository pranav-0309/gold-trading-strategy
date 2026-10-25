"""Runner tests for the opt-in session-transition strategy (FakeBroker, no IO).

Clock convention under test: ``entryTimeBroker`` is the signal-window START
(06:30 broker), so the entry fires at ``entryTimeBroker + SIGNAL_MINUTES``
(06:40 broker). On a UTC+3 broker that is 03:40 UTC and the 07:45 broker exit is
04:45 UTC on 2026-10-26.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from app.broker.base import Bar, BrokerError, PositionData
from app.broker.fake import FakeBroker
from app.db.models import DEFAULT_RISK_CONFIG, RiskConfig, SessionTransitionConfig
from app.live.orders import OrderOutcome, OrderProposal
from app.session_transition.runner import SessionTransitionRunner
from app.session_transition.strategy import ST_METHOD

GOLD = "XAUUSD-VIP"
OFFSET_HOURS = 3
BROKER_DAY = date(2026, 10, 26)


def _at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 10, 26, hour, minute, second, tzinfo=UTC)


def _saturday_at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 10, 24, hour, minute, second, tzinfo=UTC)


def _epoch(dt: datetime) -> int:
    return int(dt.timestamp())


def _bar(open_time: datetime, open_: float, close: float) -> Bar:
    return Bar(
        time=_epoch(open_time),
        open=open_,
        high=max(open_, close),
        low=min(open_, close),
        close=close,
        volume=1,
    )


def _m5_pair(body: float) -> list[Bar]:
    """The two closed M5 signal bars (03:30 / 03:35 UTC) with 10-minute body ``body``."""
    start = _at(3, 30)
    return [
        _bar(start, 3290.0, 3291.0),
        _bar(start + timedelta(minutes=5), 3291.0, 3290.0 + body),
    ]


def _m15() -> list[Bar]:
    """20 gap-free M15 bars, high-low = 2.0 each, latest opening 03:25 UTC."""
    latest = _at(3, 25)
    price = 3290.0
    bars = []
    for index in range(20):
        start = latest - timedelta(minutes=15 * (19 - index))
        bars.append(
            Bar(
                time=_epoch(start),
                open=price,
                high=price + 1.0,
                low=price - 1.0,
                close=price,
                volume=1,
            )
        )
    return bars


def _m15_with_window_bar() -> list[Bar]:
    """``_m15()`` with the newest closed bar and the 03:30-03:45 window bar blown up.

    At 03:40:05 both bars would pass a naive "closed now" filter (the 03:25 bar
    closes 03:40), so only the "closed before 03:30" cutoff keeps them out of ATR.
    """
    bars = _m15()
    bars[-1] = Bar(time=bars[-1].time, open=3290.0, high=3390.0, low=3190.0, close=3290.0, volume=1)
    return [
        *bars,
        Bar(
            time=_epoch(_at(3, 30)),
            open=3290.0,
            high=3390.0,
            low=3190.0,
            close=3290.0,
            volume=1,
        ),
    ]


class _CountingBroker(FakeBroker):
    """FakeBroker that records ``rates_from_pos`` / ``close_position`` calls."""

    def __init__(self) -> None:
        super().__init__()
        self.rates_calls: list[tuple[str, int]] = []
        self.close_calls = 0

    async def rates_from_pos(self, timeframe: Any, count: int, start: int = 0) -> list[Bar]:
        self.rates_calls.append((timeframe, count))
        return await super().rates_from_pos(timeframe, count, start)

    async def close_position(self, ticket: int) -> bool:
        self.close_calls += 1
        return await super().close_position(ticket)


def _broker(*, body: float = 2.0) -> _CountingBroker:
    broker = _CountingBroker()
    broker.rates["M5"] = _m5_pair(body)
    broker.rates["M15"] = _m15()
    return broker


def _position(ticket: int) -> PositionData:
    return PositionData(
        ticket=ticket,
        symbol=GOLD,
        side="long",
        volume=100.0,
        price_open=3300.0,
        sl=0.0,
        tp=0.0,
        time_ms=0,
        profit=0.0,
        swap=0.0,
    )


def _config(enabled: bool = True, **overrides: Any) -> RiskConfig:
    return DEFAULT_RISK_CONFIG.model_copy(
        update={"sessionTransition": SessionTransitionConfig(enabled=enabled, **overrides)}
    )


class _Store:
    def __init__(self, legs: list[dict[str, Any]] | None = None) -> None:
        self.legs = legs or []

    async def list_open(self, limit: int = 500) -> list[dict[str, Any]]:
        return list(self.legs)


class _Notifier:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def notify_text(self, text: str) -> None:
        self.texts.append(text)


class _Decisions:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def record(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


def _runner(
    broker: FakeBroker,
    store: _Store,
    *,
    cfg: RiskConfig | None = None,
    tick: tuple[float, float] | None = (3300.0, 3300.0),
    notifier: _Notifier | None = None,
    decisions: _Decisions | None = None,
    paused: bool = False,
    loop_ok: bool = True,
    trade_calls: list[tuple[OrderProposal, float]] | None = None,
) -> tuple[SessionTransitionRunner, list[tuple[OrderProposal, float]]]:
    calls = trade_calls if trade_calls is not None else []

    async def trade_fn(proposal: OrderProposal, mid: float) -> OrderOutcome:
        calls.append((proposal, mid))
        return OrderOutcome(
            status="filled",
            setup_id=proposal.setup_id,
            run_id=proposal.run_id,
            ticket=1000,
            reason=None,
            gate=None,
            attempts=1,
            comment="",
        )

    runner = SessionTransitionRunner(
        broker=broker,
        symbol=GOLD,
        trade_fn=trade_fn,
        tick_fn=lambda: tick,
        store=store,
        config_fn=lambda: _config() if cfg is None else cfg,
        notifier=notifier,
        decision_log=decisions,
        paused_fn=lambda: paused,
        loop_ok_fn=lambda: loop_ok,
        offset_hours=OFFSET_HOURS,
        poll_s=5.0,
    )
    return runner, calls


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------


async def test_disabled_strategy_touches_nothing() -> None:
    broker = _broker()
    runner, calls = _runner(broker, _Store(), cfg=_config(enabled=False))
    await runner._step(_at(3, 40, 5))
    await runner._step(_at(4, 45, 5))
    assert broker.rates_calls == []
    assert broker.orders_sent == []
    assert calls == []


async def test_paused_or_loop_not_running_touches_nothing() -> None:
    for flags in ({"paused": True}, {"loop_ok": False}):
        broker = _broker()
        runner, calls = _runner(broker, _Store(), **flags)
        await runner._step(_at(3, 40, 5))
        await runner._step(_at(4, 45, 5))
        assert broker.rates_calls == []
        assert calls == []


async def test_weekend_broker_day_is_idle() -> None:
    broker = _broker()
    decisions = _Decisions()
    notifier = _Notifier()
    runner, calls = _runner(broker, _Store(), decisions=decisions, notifier=notifier)
    await runner._step(_saturday_at(3, 40, 5))  # 06:40 broker on Saturday 2026-10-24

    assert broker.rates_calls == []
    assert calls == []
    assert decisions.rows == []
    assert notifier.texts == []


async def test_loop_not_running_blocks_the_entry() -> None:
    decisions = _Decisions()
    runner, calls = _runner(_broker(), _Store(), loop_ok=False, decisions=decisions)
    await runner._step(_at(3, 40, 5))
    assert calls == []
    assert runner._handled_date is None

    # A later poll still records the missed window, attributed to the halt.
    await runner._step(_at(3, 41, 45))
    assert len(decisions.rows) == 1
    assert decisions.rows[0]["reason"] == "st-skip"
    assert decisions.rows[0]["gate"] == "loop-halted"
    assert decisions.rows[0]["detail"] == "entry window elapsed while the core loop was halted"


async def test_loop_not_running_does_not_block_the_time_exit() -> None:
    broker = _broker()
    broker.open_positions.append(_position(7))
    runner, _ = _runner(broker, _Store([{"ticket": "7", "method": ST_METHOD}]), loop_ok=False)
    await runner._step(_at(4, 45, 5))
    assert broker.closed_tickets == [7]


# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------


async def test_long_entry_at_the_entry_instant() -> None:
    broker = _broker(body=2.0)
    runner, calls = _runner(broker, _Store())
    await runner._step(_at(3, 40, 5))

    assert len(calls) == 1
    proposal, mid = calls[0]
    assert mid == 3300.0
    assert proposal.symbol == GOLD
    assert proposal.direction == "long"
    assert proposal.method == ST_METHOD
    assert proposal.setup_id == "ST@2026-10-26"
    assert proposal.run_id == "st-2026-10-26"
    assert proposal.lots == 100.0
    assert proposal.atr == pytest.approx(2.0)
    assert proposal.sl_distance == pytest.approx(1.5)
    assert proposal.sl < proposal.entry < proposal.tp


async def test_short_entry_mirrors_the_geometry() -> None:
    broker = _broker(body=-2.0)
    runner, calls = _runner(broker, _Store())
    await runner._step(_at(3, 40, 5))

    assert len(calls) == 1
    proposal, _ = calls[0]
    assert proposal.direction == "short"
    assert proposal.method == ST_METHOD
    assert proposal.tp < proposal.entry < proposal.sl


async def test_atr_uses_only_m15_bars_closed_before_the_signal_window() -> None:
    # The huge 03:30-03:45 bar is inside the signal window: it must not reach ATR.
    broker = _broker()
    broker.rates["M15"] = _m15_with_window_bar()
    runner, calls = _runner(broker, _Store())
    await runner._step(_at(3, 40, 5))

    assert len(calls) == 1
    proposal, _ = calls[0]
    assert proposal.atr == pytest.approx(2.0)
    assert proposal.sl_distance == pytest.approx(0.75 * 2.0)


async def test_second_poll_in_the_same_window_does_not_reenter() -> None:
    runner, calls = _runner(_broker(), _Store())
    await runner._step(_at(3, 40, 5))
    await runner._step(_at(3, 40, 10))
    assert len(calls) == 1


async def test_restart_with_an_open_st_leg_does_not_reenter() -> None:
    store = _Store([{"ticket": "7", "method": ST_METHOD}])
    runner, calls = _runner(_broker(), store)
    await runner._step(_at(3, 40, 5))
    assert calls == []


async def test_restart_after_the_tolerance_does_not_enter() -> None:
    runner, calls = _runner(_broker(), _Store())
    await runner._step(_at(3, 42, 0))
    assert calls == []


# ---------------------------------------------------------------------------
# Skips
# ---------------------------------------------------------------------------


async def test_flat_body_skips_once_with_one_notification() -> None:
    decisions = _Decisions()
    notifier = _Notifier()
    runner, calls = _runner(_broker(body=0.0), _Store(), decisions=decisions, notifier=notifier)
    await runner._step(_at(3, 40, 5))

    assert calls == []
    assert len(decisions.rows) == 1
    assert decisions.rows[0]["reason"] == "st-skip"
    assert decisions.rows[0]["gate"] == "flat-open"
    assert len(notifier.texts) == 1
    assert "ST skip" in notifier.texts[0]


async def test_existing_st_leg_blocks_but_a_core_leg_does_not() -> None:
    runner, calls = _runner(_broker(), _Store([{"ticket": "7", "method": ST_METHOD}]))
    await runner._step(_at(3, 40, 5))
    assert calls == []

    runner, calls = _runner(_broker(), _Store([{"ticket": "8", "method": None}]))
    await runner._step(_at(3, 40, 5))
    assert len(calls) == 1


async def test_no_quote_retries_then_records_one_no_data_skip() -> None:
    decisions = _Decisions()
    runner, calls = _runner(_broker(), _Store(), tick=None, decisions=decisions)
    for second in (5, 10, 25):
        await runner._step(_at(3, 40, second))
    await runner._step(_at(3, 41, 25))

    assert calls == []
    assert decisions.rows == []

    await runner._step(_at(3, 41, 31))
    assert len(decisions.rows) == 1
    assert decisions.rows[0]["reason"] == "st-skip"
    assert decisions.rows[0]["gate"] == "no-data"

    await runner._step(_at(3, 41, 36))
    assert len(decisions.rows) == 1


async def test_slow_poll_after_the_tolerance_records_one_no_data_skip() -> None:
    decisions = _Decisions()
    runner, calls = _runner(_broker(), _Store(), tick=None, decisions=decisions)
    await runner._step(_at(3, 41, 25))
    assert calls == []
    assert decisions.rows == []

    # 15 s past the tolerance: the old 10-second catch-up window is long gone,
    # but the missed-window row must still be written (and never trade).
    await runner._step(_at(3, 41, 45))
    assert calls == []
    assert len(decisions.rows) == 1
    assert decisions.rows[0]["reason"] == "st-skip"
    assert decisions.rows[0]["gate"] == "no-data"
    assert runner._handled_date == BROKER_DAY

    await runner._step(_at(3, 45, 0))
    assert len(decisions.rows) == 1


# ---------------------------------------------------------------------------
# Time exit
# ---------------------------------------------------------------------------


async def test_time_exit_closes_the_open_st_leg_once() -> None:
    broker = _broker()
    broker.open_positions.append(_position(7))
    runner, _ = _runner(broker, _Store([{"ticket": "7", "method": ST_METHOD}]))
    await runner._step(_at(4, 45, 5))
    await runner._step(_at(4, 45, 10))
    assert broker.close_calls == 1
    assert broker.closed_tickets == [7]


async def test_time_exit_tolerates_a_ticket_already_closed_by_broker() -> None:
    broker = _broker()  # SL/TP fired: the store leg lingers, the broker position is gone
    notifier = _Notifier()
    runner, _ = _runner(broker, _Store([{"ticket": "7", "method": ST_METHOD}]), notifier=notifier)
    await runner._step(_at(4, 45, 5))
    await runner._step(_at(4, 45, 10))
    assert broker.close_calls == 1
    assert broker.closed_tickets == []
    assert notifier.texts == []


class _FlakyCloseBroker(FakeBroker):
    def __init__(self, failures: int) -> None:
        super().__init__()
        self.remaining_failures = failures
        self.close_calls = 0

    async def close_position(self, ticket: int) -> bool:
        self.close_calls += 1
        if self.remaining_failures:
            self.remaining_failures -= 1
            raise BrokerError("close failed")
        return await super().close_position(ticket)


async def test_close_retries_twice_then_succeeds() -> None:
    broker = _FlakyCloseBroker(failures=2)
    broker.rates["M5"] = _m5_pair(2.0)
    broker.rates["M15"] = _m15()
    broker.open_positions.append(_position(7))
    runner, _ = _runner(broker, _Store([{"ticket": "7", "method": ST_METHOD}]))

    for second in (5, 10, 15):
        await runner._step(_at(4, 45, second))

    assert broker.close_calls == 3
    assert broker.closed_tickets == [7]


async def test_close_failure_alerts_once_after_the_retry_window() -> None:
    broker = _broker()
    broker.fail_with["close_position"] = BrokerError("close unavailable")
    notifier = _Notifier()
    runner, _ = _runner(broker, _Store([{"ticket": "7", "method": ST_METHOD}]), notifier=notifier)

    await runner._step(_at(4, 45, 5))
    await runner._step(_at(4, 47, 5))
    assert len(notifier.texts) == 1
    assert "ticket 7" in notifier.texts[0]

    await runner._step(_at(4, 48, 5))
    assert len(notifier.texts) == 1


# ---------------------------------------------------------------------------
# Decision audit
# ---------------------------------------------------------------------------


async def test_filled_decision_links_the_setup_id() -> None:
    decisions = _Decisions()
    runner, calls = _runner(_broker(), _Store(), decisions=decisions)
    await runner._step(_at(3, 40, 5))

    assert len(calls) == 1
    assert len(decisions.rows) == 1
    row = decisions.rows[0]
    assert row["setup_id"] == "ST@2026-10-26"
    assert row["reason"] == "st-filled"
    assert row["context"]["traded"] is True
