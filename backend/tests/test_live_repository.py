"""Tests for the Phase 5 live-loop persistence layer (plan §4, §11 step 2).

``app/live/repository.py`` owns the live writers: trades lifecycle writes,
``equity_curve`` writes with ``live|reconciled`` provenance, and the
``loop_state`` singleton marker. All tests run against the shared ``test_db``
fixture (a clean database dropped after every test); the fixture skips when
MongoDB is unreachable.

No test touches live MT5, the network, or real LLM keys.
"""

from pathlib import Path
from typing import Any

from app.db.client import MongoDatabase
from app.db.collections import EQUITY_CURVE, LOOP_STATE, TRADES, ensure_indexes
from app.db.models import EquityPointDoc, TradeDoc

TICKET = "12345678"
OPENED_AT = 1_700_000_000_000
CLOSED_AT = 1_700_000_360_000


async def _open_ticket(repo: Any, ticket: str = TICKET) -> str:
    """Record a standard open leg and return the inserted id."""
    return await repo.record_open(
        ticket=ticket,
        symbol="XAUUSD-VIP",
        direction="long",
        lots=1.0,
        entry=2000.0,
        sl=1990.0,
        tp=2020.0,
        opened_at_ms=OPENED_AT,
        session="london",
        setup_id="setup-1",
        agent_run_id="run-1",
    )


# ---------------------------------------------------------------------------
# trades lifecycle
# ---------------------------------------------------------------------------


async def test_open_then_get_by_ticket_round_trip(test_db: MongoDatabase) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    await _open_ticket(repo)

    stored = await repo.get_by_ticket(TICKET)
    assert stored is not None
    assert stored["ticket"] == TICKET
    assert stored["status"] == "open"
    assert stored["setupId"] == "setup-1"
    assert stored["agentRunId"] == "run-1"
    assert stored["entry"] == 2000.0
    assert stored["lifecycle"][0]["kind"] == "open"
    assert stored["lifecycle"][0]["actor"] == "loop"


async def test_get_by_ticket_returns_none_when_unknown(test_db: MongoDatabase) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    assert await repo.get_by_ticket("no-such-ticket") is None


async def test_modify_updates_sl_tp_and_appends_event(test_db: MongoDatabase) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    await _open_ticket(repo)

    assert (
        await repo.record_modify(
            TICKET, sl=1995.0, tp=2020.0, timestamp_ms=OPENED_AT + 60_000, reason="break-even"
        )
        is True
    )

    stored = await repo.get_by_ticket(TICKET)
    assert stored is not None
    assert stored["sl"] == 1995.0
    assert stored["tp"] == 2020.0
    kinds = [event["kind"] for event in stored["lifecycle"]]
    assert kinds == ["open", "modify"]
    assert stored["lifecycle"][1]["reason"] == "break-even"


async def test_modify_unknown_ticket_returns_false(test_db: MongoDatabase) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    assert (
        await repo.record_modify(
            "no-such-ticket", sl=1.0, tp=2.0, timestamp_ms=OPENED_AT, reason="x"
        )
        is False
    )


async def test_partial_close_sets_remaining_lots_and_appends_one_note(
    test_db: MongoDatabase,
) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    await _open_ticket(repo)  # opened at 1.0 lots

    reason = "partial-close: broker volume 0.4 < leg lots 1"
    assert (
        await repo.record_partial_close(
            TICKET, lots=0.4, timestamp_ms=OPENED_AT + 60_000, reason=reason
        )
        is True
    )

    stored = await repo.get_by_ticket(TICKET)
    assert stored is not None
    assert stored["lots"] == 0.4
    # A partial close is not a close: the leg stays open and books no result.
    assert stored["status"] == "open"
    assert "closedAt" not in stored
    assert "pnl" not in stored
    assert [event["kind"] for event in stored["lifecycle"]] == ["open", "note"]
    event = stored["lifecycle"][1]
    assert event["timestamp"] == OPENED_AT + 60_000
    assert event["actor"] == "broker"
    assert event["reason"] == reason
    assert event["price"] is None
    assert event["sl"] is None
    assert event["tp"] is None


async def test_partial_close_unknown_ticket_returns_false_and_writes_nothing(
    test_db: MongoDatabase,
) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)

    assert (
        await repo.record_partial_close(
            "no-such-ticket", lots=0.4, timestamp_ms=OPENED_AT, reason="partial-close: x"
        )
        is False
    )
    assert await test_db[TRADES].count_documents({}) == 0


async def test_close_resolves_leg_and_drops_it_from_list_open(
    test_db: MongoDatabase,
) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    await _open_ticket(repo)
    assert await repo.count_open() == 1

    assert (
        await repo.record_close(
            TICKET,
            exit_price=2010.0,
            closed_at_ms=CLOSED_AT,
            pnl=1000.0,
            outcome="win",
            close_reason="tp",
        )
        is True
    )

    stored = await repo.get_by_ticket(TICKET)
    assert stored is not None
    assert stored["status"] == "closed"
    assert stored["exit"] == 2010.0
    assert stored["closedAt"] == CLOSED_AT
    assert stored["pnl"] == 1000.0
    assert stored["outcome"] == "win"
    assert stored["closeReason"] == "tp"
    assert [event["kind"] for event in stored["lifecycle"]] == ["open", "close"]
    assert await repo.count_open() == 0
    assert await repo.list_open() == []


async def test_close_unknown_ticket_returns_false(test_db: MongoDatabase) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    assert (
        await repo.record_close(
            "no-such-ticket",
            exit_price=1.0,
            closed_at_ms=CLOSED_AT,
            pnl=0.0,
            outcome="breakeven",
            close_reason="unknown-exit",
        )
        is False
    )


async def test_externally_opened_leg_is_flagged(test_db: MongoDatabase) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    await repo.record_open(
        ticket="999",
        symbol="XAUUSD-VIP",
        direction="short",
        lots=0.5,
        entry=2010.0,
        sl=2020.0,
        tp=1990.0,
        opened_at_ms=OPENED_AT,
        session="new-york",
        externally_opened=True,
        reason="adopted at startup recovery",
    )

    stored = await repo.get_by_ticket("999")
    assert stored is not None
    assert stored["externallyOpened"] is True
    assert stored["lifecycle"][0]["kind"] == "adopt"


async def test_list_open_returns_only_open_legs_oldest_first(
    test_db: MongoDatabase,
) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    await _open_ticket(repo, ticket="t-1")
    await repo.record_open(
        ticket="t-2",
        symbol="XAUUSD-VIP",
        direction="short",
        lots=0.5,
        entry=2010.0,
        sl=2020.0,
        tp=1990.0,
        opened_at_ms=OPENED_AT + 1_000,
        session="new-york",
    )
    await repo.record_close(
        "t-1",
        exit_price=2005.0,
        closed_at_ms=CLOSED_AT,
        pnl=500.0,
        outcome="win",
        close_reason="tp",
    )

    open_legs = await repo.list_open()
    assert [leg["ticket"] for leg in open_legs] == ["t-2"]


# ---------------------------------------------------------------------------
# excursion persistence (§2.8): the trailing high-water mark on the leg
# ---------------------------------------------------------------------------


async def test_open_with_excursion_round_trip(test_db: MongoDatabase) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    await repo.record_open(
        ticket=TICKET,
        symbol="XAUUSD-VIP",
        direction="long",
        lots=1.0,
        entry=2000.0,
        sl=1990.0,
        tp=2020.0,
        opened_at_ms=OPENED_AT,
        session="london",
        excursion=2005.0,
    )

    stored = await repo.get_by_ticket(TICKET)
    assert stored is not None
    assert stored["excursion"] == 2005.0


async def test_open_without_excursion_omits_key(test_db: MongoDatabase) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    await _open_ticket(repo)

    stored = await repo.get_by_ticket(TICKET)
    assert stored is not None
    assert "excursion" not in stored


async def test_record_open_persists_method_and_contract_surfaces_it(
    test_db: MongoDatabase,
) -> None:
    """P2-1: the method tag round-trips and ``to_contract_trade`` exposes it."""
    from app.live.repository import TradeLifecycleRepository, to_contract_trade

    repo = TradeLifecycleRepository(test_db)
    await repo.record_open(
        ticket=TICKET,
        symbol="XAUUSD-VIP",
        direction="long",
        lots=1.0,
        entry=2000.0,
        sl=1990.0,
        tp=2020.0,
        opened_at_ms=OPENED_AT,
        session="london",
        setup_id="setup-1",
        method="detector_only",
    )
    await repo.record_close(
        TICKET,
        exit_price=2010.0,
        closed_at_ms=CLOSED_AT,
        pnl=1000.0,
        outcome="win",
        close_reason="tp",
    )

    stored = await repo.get_by_ticket(TICKET)
    assert stored is not None
    assert stored["method"] == "detector_only"

    closed = await repo.list_closed()
    assert closed[0]["method"] == "detector_only"
    # A leg without a method reshapes to None (adopted/pre-method rows).
    assert to_contract_trade({"ticket": "x"})["method"] is None


async def test_record_open_without_method_stores_none(test_db: MongoDatabase) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    await _open_ticket(repo)

    stored = await repo.get_by_ticket(TICKET)
    assert stored is not None
    assert stored["method"] is None


async def test_save_excursion_persists_without_event(test_db: MongoDatabase) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    await _open_ticket(repo)

    assert await repo.save_excursion(TICKET, 2005.0) is True

    stored = await repo.get_by_ticket(TICKET)
    assert stored is not None
    assert stored["excursion"] == 2005.0
    assert [event["kind"] for event in stored["lifecycle"]] == ["open"]
    assert await repo.save_excursion("no-such-ticket", 1.0) is False


async def test_record_modify_with_excursion_sets_key(test_db: MongoDatabase) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    await _open_ticket(repo)

    assert (
        await repo.record_modify(
            TICKET,
            sl=1995.0,
            tp=2020.0,
            timestamp_ms=OPENED_AT + 60_000,
            reason="trailing",
            excursion=2008.0,
        )
        is True
    )

    stored = await repo.get_by_ticket(TICKET)
    assert stored is not None
    assert stored["excursion"] == 2008.0
    assert [event["kind"] for event in stored["lifecycle"]] == ["open", "modify"]


# ---------------------------------------------------------------------------
# equity_curve with live|reconciled provenance
# ---------------------------------------------------------------------------


async def test_equity_live_and_reconciled_points_round_trip(
    test_db: MongoDatabase,
) -> None:
    from app.live.repository import EquityCurveRepository

    repo = EquityCurveRepository(test_db)
    await repo.record_point(
        timestamp_ms=OPENED_AT,
        balance=100_000.0,
        equity=100_100.0,
        open_exposure=0.5,
        drawdown_pct=0.0,
        provenance="live",
    )
    await repo.record_point(
        timestamp_ms=OPENED_AT + 5_000,
        balance=100_000.0,
        equity=100_090.0,
        open_exposure=0.5,
        drawdown_pct=0.01,
        provenance="reconciled",
    )

    latest = await repo.get_latest(10)
    assert [point.provenance for point in latest] == ["live", "reconciled"]
    assert [point.timestamp for point in latest] == [OPENED_AT, OPENED_AT + 5_000]

    live_only = await repo.get_latest(10, provenance="live")
    assert [point.provenance for point in live_only] == ["live"]
    assert await repo.get_latest(0) == []


async def test_equity_repository_satisfies_engine_writer_protocol(
    test_db: MongoDatabase,
) -> None:
    """The Mongo writer plugs into ``EquityEngine.maybe_persist`` unchanged."""
    from app.db.models import EquityPointDoc
    from app.live.equity import EquityCurveWriter
    from app.live.repository import EquityCurveRepository

    repo: EquityCurveWriter = EquityCurveRepository(test_db)
    await repo.append(
        EquityPointDoc(
            timestamp=OPENED_AT,
            balance=100_000.0,
            equity=100_100.0,
            openExposure=0.5,
            drawdownPct=0.0,
            provenance="live",
        )
    )
    assert [point.equity for point in await repo.get_latest(5)] == [100_100.0]


# ---------------------------------------------------------------------------
# loop_state singleton marker
# ---------------------------------------------------------------------------


async def test_loop_state_get_returns_defaults_when_absent(
    test_db: MongoDatabase,
) -> None:
    from app.live.repository import LoopStateRepository

    repo = LoopStateRepository(test_db)
    state = await repo.get()
    assert state.heartbeatMs == 0
    assert state.cycle == 0
    assert state.activeTickets == []
    assert state.inFlightSetupId is None
    assert state.skipCount == 0
    assert state.parityMismatchCount == 0
    assert state.lastTradedSetupId is None
    assert state.lastTradedAtMs == 0


async def test_loop_state_heartbeat_and_counters_round_trip(
    test_db: MongoDatabase,
) -> None:
    from app.live.repository import LoopStateRepository

    repo = LoopStateRepository(test_db)
    await repo.heartbeat(
        heartbeat_ms=OPENED_AT,
        cycle=42,
        active_tickets=[TICKET],
        in_flight_setup_id="setup-1",
        in_flight_run_id="run-1",
    )
    await repo.record_skip()
    await repo.record_skip(count=2)
    await repo.record_parity_mismatch()

    state = await repo.get()
    assert state.heartbeatMs == OPENED_AT
    assert state.cycle == 42
    assert state.activeTickets == [TICKET]
    assert state.inFlightSetupId == "setup-1"
    assert state.inFlightRunId == "run-1"
    assert state.skipCount == 3
    assert state.parityMismatchCount == 1
    assert await test_db[LOOP_STATE].count_documents({}) == 1


async def test_record_traded_setup_survives_heartbeat(test_db: MongoDatabase) -> None:
    """The traded-setup marker persists and heartbeat never clobbers it."""
    from app.live.repository import LoopStateRepository

    repo = LoopStateRepository(test_db)
    await repo.record_traded_setup("M15@1790262900000", 1790263000000)
    state = await repo.get()
    assert state.lastTradedSetupId == "M15@1790262900000"
    assert state.lastTradedAtMs == 1790263000000

    # A later heartbeat writes its fixed key set and must preserve the marker.
    await repo.heartbeat(heartbeat_ms=1790263100000, cycle=7, active_tickets=[])
    state = await repo.get()
    assert state.heartbeatMs == 1790263100000
    assert state.cycle == 7
    assert state.lastTradedSetupId == "M15@1790262900000"
    assert state.lastTradedAtMs == 1790263000000
    assert await test_db[LOOP_STATE].count_documents({}) == 1


def test_legacy_loop_state_doc_validates_against_extended_model() -> None:
    """Old loop_state docs (no traded-setup fields) validate to the defaults."""
    from app.db.models import LoopStateDoc

    legacy: dict[str, Any] = {
        "heartbeatMs": 1,
        "cycle": 2,
        "activeTickets": ["T-1"],
    }
    doc = LoopStateDoc.model_validate(legacy)
    assert doc.lastTradedSetupId is None
    assert doc.lastTradedAtMs == 0


# ---------------------------------------------------------------------------
# additive schema: legacy documents validate unchanged
# ---------------------------------------------------------------------------


def test_legacy_trade_doc_validates_against_extended_model() -> None:
    legacy: dict[str, Any] = {
        "entry": 2000.0,
        "exit": 2010.0,
        "sl": 1990.0,
        "tp": 2020.0,
        "lots": 1.0,
        "direction": "long",
        "openedAt": OPENED_AT,
        "closedAt": CLOSED_AT,
        "pnl": 1000.0,
        "rMultiple": 1.0,
        "outcome": "win",
        "session": "london",
        "mfe": 1200.0,
        "mae": -100.0,
    }
    doc = TradeDoc.model_validate(legacy)
    assert doc.ticket is None
    assert doc.lifecycle == []
    assert doc.externallyOpened is False
    assert doc.method is None


def test_trade_doc_accepts_method_tag() -> None:
    """P2-1: the additive ``method`` field validates on a closed leg."""
    doc = TradeDoc.model_validate(
        {
            "entry": 2000.0,
            "exit": 2010.0,
            "sl": 1990.0,
            "tp": 2020.0,
            "lots": 1.0,
            "direction": "long",
            "openedAt": OPENED_AT,
            "closedAt": CLOSED_AT,
            "pnl": 1000.0,
            "rMultiple": 1.0,
            "outcome": "win",
            "session": "london",
            "mfe": 1200.0,
            "mae": -100.0,
            "method": "forecaster_only",
        }
    )
    assert doc.method == "forecaster_only"


def test_legacy_equity_doc_validates_against_extended_model() -> None:
    legacy: dict[str, Any] = {
        "timestamp": OPENED_AT,
        "balance": 100_000.0,
        "equity": 100_100.0,
        "openExposure": 0.5,
        "drawdownPct": 0.0,
    }
    doc = EquityPointDoc.model_validate(legacy)
    assert doc.provenance is None


async def test_closed_live_leg_validates_as_trade_doc(
    test_db: MongoDatabase,
) -> None:
    from app.live.repository import TradeLifecycleRepository

    repo = TradeLifecycleRepository(test_db)
    await _open_ticket(repo)
    await repo.record_close(
        TICKET,
        exit_price=2010.0,
        closed_at_ms=CLOSED_AT,
        pnl=1000.0,
        outcome="win",
        close_reason="tp",
    )

    raw = await test_db[TRADES].find_one({"ticket": TICKET})
    assert raw is not None
    # Closed legs carry every legacy required field, so the frozen shape holds.
    TradeDoc.model_validate(raw)


async def test_ensure_indexes_covers_live_keys(test_db: MongoDatabase) -> None:
    await ensure_indexes(test_db, 90)

    trade_indexes = await test_db[TRADES].index_information()
    keys = [spec.get("key") for spec in trade_indexes.values()]
    assert [("ticket", 1)] in keys

    equity_indexes = await test_db[EQUITY_CURVE].index_information()
    equity_keys = [spec.get("key") for spec in equity_indexes.values()]
    assert [("timestamp", 1)] in equity_keys


def test_live_modules_forbid_heavy_imports() -> None:
    """Hard rule (plan §4): nothing in app/live may need MT5/torch/langgraph."""
    forbidden = ("MetaTrader5", "timesfm", "torch", "langgraph")
    live_dir = Path(__file__).resolve().parent.parent / "app" / "live"
    sources = sorted(live_dir.glob("*.py"))
    assert sources, "app/live must contain modules"
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for name in forbidden:
            assert f"import {name}" not in text and f"from {name}" not in text, (
                f"{path.name} references forbidden dependency {name}"
            )
