"""Pre-trade revalidation + order-send tests (Phase 5 plan §12 order rows).

``app/live/orders.py`` re-checks the pipeline's sized proposal against a fresh
snapshot before sending: fresh-gate trip → veto, moved market → ``entry-stale``
skip, ambiguous-timeout retry reconciles positions first (no double-fill),
``OrderRejected`` is recorded with no retry, retryable IPC faults retry bounded
then record failure, and every send carries the setup id as its comment.

No live MT5, no network, no keys: every test drives ``FakeBroker`` or a small
scripted subclass, plus in-memory writer/audit doubles. No Mongo fixture.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

import pytest

from app.broker.base import MarketClosed, PositionData, TransientIpcError
from app.broker.fake import FakeBroker, make_spec
from app.db.models import DEFAULT_RISK_CONFIG
from app.live.orders import (
    DEFAULT_MAX_ENTRY_SLIPPAGE_POINTS,
    GateSnapshot,
    InMemoryOrderAudit,
    OrderProposal,
    _new_fill_since,
    _record_fill,
    adverse_drift_points,
    build_order_comment,
    entry_drift_points,
    place_order,
    revalidate,
)
from app.risk.session import session_for_timestamp

GOLD = "XAUUSD-VIP"
ENTRY = 2650.0
NOW = datetime(2026, 9, 16, 12, 0, 0)  # Wednesday noon UTC: session open, no rollover
NOW_MS = int(datetime(2026, 9, 16, 12, 0, tzinfo=UTC).timestamp() * 1000)


async def _no_sleep(_: float) -> None:
    """Backoff replacement: retries stay synchronous in tests."""
    return None


def _gates(**overrides: Any) -> GateSnapshot:
    """Fresh-gate snapshot with healthy defaults; ``overrides`` per test."""
    fields: dict[str, Any] = {
        "equity": 100_000.0,
        "spec": make_spec(GOLD),
        "now": NOW,
        "config": DEFAULT_RISK_CONFIG,
        "day_baseline": 100_000.0,
        "peak_equity": 100_000.0,
    }
    fields.update(overrides)
    return GateSnapshot(**fields)


def _proposal(**overrides: Any) -> OrderProposal:
    """Pipeline-sized proposal matching the healthy snapshot (lots 0.01)."""
    fields: dict[str, Any] = {
        "symbol": GOLD,
        "direction": "long",
        "entry": ENTRY,
        "sl": ENTRY - 5.0,
        "tp": ENTRY + 10.0,
        "lots": 0.01,
        "setup_id": "setup-1",
        "run_id": "run-1",
    }
    fields.update(overrides)
    return OrderProposal(**fields)


class MemoryLegWriter:
    """In-memory ``OpenLegWriter`` double (no Mongo)."""

    def __init__(self) -> None:
        self.opens: list[dict[str, Any]] = []

    async def record_open(
        self,
        ticket: str,
        *,
        symbol: str,
        direction: Literal["long", "short"],
        lots: float,
        entry: float,
        sl: float,
        tp: float,
        opened_at_ms: int,
        session: str,
        setup_id: str | None = None,
        agent_run_id: str | None = None,
        risk_inputs: dict[str, Any] | None = None,
        externally_opened: bool = False,
        actor: str = "loop",
        reason: str | None = None,
        method: str | None = None,
    ) -> str:
        self.opens.append(
            {
                "ticket": ticket,
                "symbol": symbol,
                "direction": direction,
                "lots": lots,
                "entry": entry,
                "session": session,
                "openedAt": opened_at_ms,
                "setupId": setup_id,
                "agentRunId": agent_run_id,
                "method": method,
                "riskInputs": risk_inputs,
            }
        )
        return f"mem-{ticket}"


class FillThenTimeoutBroker(FakeBroker):
    """The broker filled, then the IPC channel timed out: first send raises
    after inserting the position, so a naive retry would double-fill."""

    def __init__(self) -> None:
        super().__init__()
        self.order_rejection = None
        self.send_calls = 0

    async def order_send_market(  # type: ignore[override]
        self,
        symbol: str,
        side: Literal["long", "short"],
        volume: float,
        sl: float,
        tp: float,
        comment: str = "",
    ) -> int:
        self.send_calls += 1
        if self.send_calls == 1:
            self.orders_sent.append((symbol, side, volume, sl, tp, comment))
            ticket = self._next_ticket
            self._next_ticket += 1
            self.open_positions.append(
                PositionData(
                    ticket=ticket,
                    symbol=symbol,
                    side=side,
                    volume=volume,
                    price_open=ENTRY,
                    sl=sl,
                    tp=tp,
                    time_ms=0,
                    profit=0.0,
                    swap=0.0,
                )
            )
            raise TransientIpcError("IPC timeout after fill")
        return await super().order_send_market(symbol, side, volume, sl, tp, comment)


class AlwaysTimeoutBroker(FakeBroker):
    """Always raises a retryable fault, but records every attempt's comment first
    (``FakeBroker`` raises from ``_check`` before logging, so it cannot assert
    per-attempt idempotency on the failure path)."""

    def __init__(self) -> None:
        super().__init__()
        self.order_rejection = None
        self.attempt_comments: list[str] = []

    async def order_send_market(  # type: ignore[override]
        self,
        symbol: str,
        side: Literal["long", "short"],
        volume: float,
        sl: float,
        tp: float,
        comment: str = "",
    ) -> int:
        self.attempt_comments.append(comment)
        raise TransientIpcError("IPC timeout")


class FlakyOnceBroker(FakeBroker):
    """Fails the first send with a retryable fault, then behaves normally."""

    def __init__(self) -> None:
        super().__init__()
        self.order_rejection = None
        self.send_calls = 0

    async def order_send_market(  # type: ignore[override]
        self,
        symbol: str,
        side: Literal["long", "short"],
        volume: float,
        sl: float,
        tp: float,
        comment: str = "",
    ) -> int:
        self.send_calls += 1
        if self.send_calls == 1:
            self.orders_sent.append((symbol, side, volume, sl, tp, comment))
            raise TransientIpcError("IPC timeout")
        return await super().order_send_market(symbol, side, volume, sl, tp, comment)


# ---------------------------------------------------------------------------
# pure helpers
# ---------------------------------------------------------------------------


def test_build_order_comment_always_carries_setup_id() -> None:
    assert "setup-1" in build_order_comment("setup-1")


def test_build_order_comment_truncates_to_mt5_limit() -> None:
    comment = build_order_comment("s" * 100)
    assert len(comment) <= 31
    assert "s" in comment


def test_entry_drift_points_scales_by_point() -> None:
    assert entry_drift_points(ENTRY, ENTRY + 0.50, 0.01) == 50.0
    assert entry_drift_points(ENTRY, ENTRY, 0.01) == 0.0


def test_default_entry_slippage_is_twenty_points() -> None:
    assert DEFAULT_MAX_ENTRY_SLIPPAGE_POINTS == 20.0


def test_adverse_drift_points_is_directional() -> None:
    # Long: higher is adverse, lower is favorable.
    assert adverse_drift_points(ENTRY, ENTRY + 0.20, 0.01, "long") == pytest.approx(20.0)
    assert adverse_drift_points(ENTRY, ENTRY - 0.20, 0.01, "long") == 0.0
    # Short: lower is adverse, higher is favorable.
    assert adverse_drift_points(ENTRY, ENTRY - 0.20, 0.01, "short") == pytest.approx(20.0)
    assert adverse_drift_points(ENTRY, ENTRY + 0.20, 0.01, "short") == 0.0
    # Raw price distance when the point size is unknown.
    assert adverse_drift_points(ENTRY, ENTRY + 0.25, 0.0, "long") == pytest.approx(0.25)


def test_revalidate_passes_on_healthy_snapshot() -> None:
    assert revalidate(_proposal(), _gates(), price=ENTRY).veto is None


def test_revalidate_trips_daily_loss_on_fresh_snapshot() -> None:
    sizing = revalidate(_proposal(), _gates(equity=95_000.0), price=ENTRY)
    assert sizing.veto is not None
    assert sizing.veto.gate == "daily_loss"


# ---------------------------------------------------------------------------
# §12 order rows
# ---------------------------------------------------------------------------


async def test_fill_happy_path_links_ids_and_records_open() -> None:
    broker = FakeBroker()
    broker.order_rejection = None
    trades = MemoryLegWriter()
    audit = InMemoryOrderAudit()

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY,
        gates=_gates(),
        sleep=_no_sleep,
        trades=trades,
        audit=audit,
        opened_at_ms=1_700_000_000_000,
    )

    assert outcome.status == "filled"
    assert outcome.ticket is not None
    assert outcome.setup_id == "setup-1"
    assert outcome.run_id == "run-1"
    assert outcome.attempts == 1
    assert outcome.reconciled is False
    # Normal send path: only a ticket comes back, so the persisted entry is
    # the pre-send quote estimate, flagged for downstream analysis.
    assert outcome.fill_estimated is True
    # Idempotency comment present on the single send.
    assert len(broker.orders_sent) == 1
    assert broker.orders_sent[0][5] == outcome.comment
    assert "setup-1" in outcome.comment
    # Fill persisted through the open-leg writer with the id links.
    assert len(trades.opens) == 1
    assert trades.opens[0]["ticket"] == str(outcome.ticket)
    assert trades.opens[0]["setupId"] == "setup-1"
    assert trades.opens[0]["agentRunId"] == "run-1"
    # Every outcome is audited.
    assert audit.outcomes == [outcome]


async def test_fresh_gate_trip_vetoes_with_no_send() -> None:
    broker = FakeBroker()
    broker.order_rejection = None
    audit = InMemoryOrderAudit()

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY,
        gates=_gates(equity=95_000.0),  # −5% day: trips the 4% gate mid-run
        sleep=_no_sleep,
        audit=audit,
    )

    assert outcome.status == "gate-veto"
    assert outcome.gate == "daily_loss"
    assert outcome.reason == "risk-daily_loss"
    assert outcome.ticket is None
    assert outcome.attempts == 0
    assert broker.orders_sent == []
    assert audit.outcomes == [outcome]


async def test_stale_price_skips_without_chase() -> None:
    broker = FakeBroker()
    broker.order_rejection = None
    audit = InMemoryOrderAudit()

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY + 5.0,  # 500 points of drift at point 0.01
        gates=_gates(),
        max_entry_slippage_points=50.0,
        sleep=_no_sleep,
        audit=audit,
    )

    assert outcome.status == "entry-stale"
    assert outcome.reason == "entry-stale"
    assert outcome.ticket is None
    assert outcome.attempts == 0
    assert broker.orders_sent == []
    assert audit.outcomes == [outcome]


async def test_default_budget_allows_favorable_long_move() -> None:
    broker = FakeBroker()
    broker.order_rejection = None

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY - 0.50,  # cheaper long entry: favorable
        gates=_gates(),
        sleep=_no_sleep,
    )

    assert outcome.status == "filled"


async def test_replay_01_15_trade_rejects_50_point_adverse_fill() -> None:
    """The 01:15 live trade filled $0.50 worse; the default 20-point gate skips it."""
    broker = FakeBroker()
    broker.order_rejection = None

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY + 0.50,  # exactly the live 01:15 adverse fill
        gates=_gates(),
        sleep=_no_sleep,
    )

    assert outcome.status == "entry-stale"
    assert broker.orders_sent == []


async def test_invalid_quote_is_rejected_not_treated_as_favorable() -> None:
    broker = FakeBroker()
    broker.order_rejection = None

    for price in (0.0, -1.0, float("nan")):
        outcome = await place_order(
            _proposal(),
            broker=broker,
            current_price=price,
            gates=_gates(),
            sleep=_no_sleep,
        )
        assert outcome.status == "entry-stale"
        assert outcome.reason == "invalid-price"

    assert broker.orders_sent == []


async def test_default_budget_rejects_adverse_long_move() -> None:
    broker = FakeBroker()
    broker.order_rejection = None

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY + 0.21,  # 21 points worse for a long
        gates=_gates(),
        sleep=_no_sleep,
    )

    assert outcome.status == "entry-stale"
    assert broker.orders_sent == []


async def test_default_budget_boundary_is_inclusive() -> None:
    broker = FakeBroker()
    broker.order_rejection = None

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY + 0.20,  # exactly 20 points adverse
        gates=_gates(),
        sleep=_no_sleep,
    )

    assert outcome.status == "filled"


async def test_short_adverse_move_is_rejected_and_favorable_allowed() -> None:
    broker = FakeBroker()
    broker.order_rejection = None
    short = _proposal(direction="short", sl=ENTRY + 5.0, tp=ENTRY - 10.0)

    favorable = await place_order(
        short,
        broker=broker,
        current_price=ENTRY + 0.50,  # higher short entry: favorable
        gates=_gates(),
        sleep=_no_sleep,
    )
    assert favorable.status == "filled"

    broker2 = FakeBroker()
    broker2.order_rejection = None
    adverse = await place_order(
        short,
        broker=broker2,
        current_price=ENTRY - 0.21,  # 21 points worse for a short
        gates=_gates(),
        sleep=_no_sleep,
    )
    assert adverse.status == "entry-stale"
    assert broker2.orders_sent == []


async def test_staleness_boundary_is_inclusive() -> None:
    broker = FakeBroker()
    broker.order_rejection = None

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY + 0.50,  # exactly 50 points
        gates=_gates(),
        max_entry_slippage_points=50.0,
        sleep=_no_sleep,
    )

    assert outcome.status == "filled"


async def test_order_rejected_recorded_with_no_retry() -> None:
    broker = FakeBroker()  # default scripted rejection (10009)
    assert broker.order_rejection is not None
    audit = InMemoryOrderAudit()

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY,
        gates=_gates(),
        sleep=_no_sleep,
        audit=audit,
    )

    assert outcome.status == "rejected"
    assert outcome.attempts == 1
    assert outcome.ticket is None
    assert "10009" in (outcome.reason or "")
    assert len(broker.orders_sent) == 1
    assert "setup-1" in broker.orders_sent[0][5]
    assert audit.outcomes == [outcome]


async def test_retryable_ipc_bounded_retries_then_recorded_failure() -> None:
    broker = AlwaysTimeoutBroker()
    audit = InMemoryOrderAudit()

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY,
        gates=_gates(),
        max_retries=2,
        sleep=_no_sleep,
        audit=audit,
    )

    assert outcome.status == "failed"
    assert outcome.attempts == 3  # 1 send + 2 bounded retries
    assert outcome.ticket is None
    assert "TransientIpcError" in (outcome.reason or "")
    assert broker.open_positions == []
    # Idempotency comment present on every send.
    assert len(broker.attempt_comments) == 3
    assert all("setup-1" in comment for comment in broker.attempt_comments)
    assert audit.outcomes == [outcome]


async def test_retryable_ipc_recovers_on_retry() -> None:
    broker = FlakyOnceBroker()

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY,
        gates=_gates(),
        max_retries=2,
        sleep=_no_sleep,
    )

    assert outcome.status == "filled"
    assert outcome.attempts == 2
    assert outcome.reconciled is False
    assert len(broker.open_positions) == 1


async def test_ambiguous_timeout_reconciles_first_no_double_fill() -> None:
    broker = FillThenTimeoutBroker()
    trades = MemoryLegWriter()
    audit = InMemoryOrderAudit()

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY,
        gates=_gates(),
        max_retries=2,
        sleep=_no_sleep,
        trades=trades,
        audit=audit,
    )

    assert outcome.status == "filled"
    assert outcome.reconciled is True
    assert outcome.attempts == 1  # adopted, never resent
    # Reconciled path adopts the broker position's price_open (broker truth),
    # so the persisted entry is NOT an estimate.
    assert outcome.fill_estimated is False
    assert broker.send_calls == 1
    assert len(broker.open_positions) == 1
    assert outcome.ticket == broker.open_positions[0].ticket
    assert len(trades.opens) == 1
    assert audit.outcomes == [outcome]


async def test_non_retryable_fault_fails_fast_with_no_retry() -> None:
    broker = FakeBroker()
    broker.order_rejection = None
    broker.fail_with["order_send_market"] = MarketClosed("no quotes")

    outcome = await place_order(
        _proposal(),
        broker=broker,
        current_price=ENTRY,
        gates=_gates(),
        max_retries=3,
        sleep=_no_sleep,
    )

    assert outcome.status == "failed"
    assert outcome.attempts == 1
    assert "MarketClosed" in (outcome.reason or "")


async def test_invalid_lots_never_sends() -> None:
    broker = FakeBroker()
    broker.order_rejection = None

    outcome = await place_order(
        _proposal(lots=0.0),
        broker=broker,
        current_price=ENTRY,
        gates=_gates(),
        sleep=_no_sleep,
    )

    assert outcome.status == "failed"
    assert outcome.reason == "invalid-lots"
    assert outcome.attempts == 0
    assert broker.orders_sent == []


# ---------------------------------------------------------------------------
# P0-2 — session derivation + P0-5 reconcile-read observability
# ---------------------------------------------------------------------------


async def test_record_fill_derives_valid_session_from_opened_at_ms() -> None:
    trades = MemoryLegWriter()
    await _record_fill(
        trades,
        ticket=42,
        proposal=_proposal(),  # session defaults to the literal "live"
        lots=0.01,
        fill_price=ENTRY,
        opened_at_ms=NOW_MS,
    )

    assert len(trades.opens) == 1
    assert trades.opens[0]["session"] == session_for_timestamp(NOW_MS)
    assert trades.opens[0]["session"] == "london"
    assert trades.opens[0]["session"] != "live"


async def test_record_fill_keeps_explicit_known_session() -> None:
    trades = MemoryLegWriter()
    await _record_fill(
        trades,
        ticket=42,
        proposal=_proposal(session="newyork"),
        lots=0.01,
        fill_price=ENTRY,
        opened_at_ms=NOW_MS,
    )

    assert trades.opens[0]["session"] == "newyork"


async def test_new_fill_since_logs_warning_and_returns_none_on_broker_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    broker = FakeBroker()
    broker.fail_with["positions"] = MarketClosed("no quotes")

    with caplog.at_level(logging.WARNING):
        result = await _new_fill_since(broker, frozenset(), GOLD)

    assert result is None
    assert "reconcile read failed" in caplog.text


async def test_record_fill_persists_entry_atr_and_sl_distance() -> None:
    """Review F3: entry ATR/SL distance ride onto the leg so live trailing works."""
    trades = MemoryLegWriter()
    await _record_fill(
        trades,
        ticket=42,
        proposal=_proposal(atr=2.5, sl_distance=5.0),
        lots=0.01,
        fill_price=ENTRY,
        opened_at_ms=NOW_MS,
    )
    assert trades.opens[0]["riskInputs"] == {"atr": 2.5, "slDistance": 5.0}


async def test_record_fill_omits_risk_inputs_when_atr_unknown() -> None:
    """No ATR → no riskInputs, so behaviour is exactly as before (trailing skipped)."""
    trades = MemoryLegWriter()
    await _record_fill(
        trades,
        ticket=42,
        proposal=_proposal(),  # atr/sl_distance default None
        lots=0.01,
        fill_price=ENTRY,
        opened_at_ms=NOW_MS,
    )
    assert trades.opens[0]["riskInputs"] is None
