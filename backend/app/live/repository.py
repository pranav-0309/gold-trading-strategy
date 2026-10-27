"""Live-loop persistence: trades lifecycle, equity curve, loop-state marker.

Phase 5 plan §4 + §11 step 2. Three repositories, one per concern:

* :class:`TradeLifecycleRepository` — one ``trades`` document per MT5 ticket
  (``status`` ``open`` → ``closed``) with every transition appended to its
  ``lifecycle`` array (plan §7.2). The broker owns truth; these documents are
  the audit mirror.
* :class:`EquityCurveRepository` — ``equity_curve`` writes carrying the
  ``live``/``reconciled`` provenance marker (plan §8). Implements the
  :class:`app.live.equity.EquityCurveWriter` protocol structurally (``append``),
  so the equity engine persists through it unchanged.
* :class:`LoopStateRepository` — the ``loop_state`` singleton marker:
  heartbeat stamp + cycle counter (the watchdog's stall signal, plan §9),
  active tickets, in-flight setup/pipeline-run ids (crash recovery, plan
  §9.1), and skip/parity counters (plan §10).

Additive schema only (plan §11): the new keys are optional on
:class:`~app.db.models.TradeDoc`/:class:`~app.db.models.EquityPointDoc`, so
pre-Phase-5 documents validate unchanged. Open legs omit the close-side
fields until :meth:`TradeLifecycleRepository.record_close` resolves them, so
they are read back as raw documents; closed legs carry every legacy field and
validate as ``TradeDoc`` exactly like older rows.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

from pymongo import ASCENDING, DESCENDING

from app.db.client import MongoDatabase
from app.db.collections import EQUITY_CURVE, LOOP_STATE, LOOP_STATE_ID, TRADES
from app.db.models import EquityPointDoc, LoopStateDoc
from app.logging_setup import log_extra

logger = logging.getLogger(__name__)

LifecycleKind = Literal["open", "modify", "close", "adopt", "reconcile", "note"]
LifecycleActor = Literal["loop", "broker", "operator", "weekend", "kill-switch"]
TradeDirection = Literal["long", "short"]
TradeOutcome = Literal["win", "loss", "breakeven"]
EquityProvenance = Literal["live", "reconciled"]

_OPEN = "open"
_CLOSED = "closed"

#: Contract ``TradingSession`` values accepted as a ``session`` filter (mirrors
#: ``TradingSession`` in ``app.backtest.runner``). ``"unknown"`` is stored on
#: adopted/externally-opened legs and passed through on reads, but it is NOT a
#: valid filter value.
KNOWN_TRADE_SESSIONS = ("asian", "london", "newyork", "rollover")

#: Valid ``direction`` / ``outcome`` filter values (the ``TradeDoc`` unions).
TRADE_DIRECTIONS = ("long", "short")
TRADE_OUTCOMES = ("win", "loss", "breakeven")


def _without_id(document: dict[str, Any]) -> dict[str, Any]:
    """Return ``document`` without its server-side ``_id``."""
    return {key: value for key, value in document.items() if key != "_id"}


def _stored_float(value: Any, default: float = 0.0, *, field: str = "value") -> float:
    """Return ``value`` as float when it is a stored number, else ``default``.

    Log-and-coerce on unexpected types (anything neither int/float nor None):
    the row still maps to ``default``, but the coercion leaves a signal in the
    logs instead of rendering silently (e.g. a corrupt ``lots`` as ``0.0``).
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if value is not None:
        logger.warning(
            "Coercing non-numeric stored value",
            extra=log_extra(field=field, value_type=type(value).__name__),
        )
    return default


def to_contract_trade(document: dict[str, Any]) -> dict[str, Any]:
    """Reshape one ``trades`` document to the contract ``Trade`` (field-for-field).

    ``id`` is the MT5 ticket as a string (stable, unique, consistent with
    ``Position.id = str(ticket)``); pre-ticket legacy rows without a ticket
    fall back to the server-side ``_id`` so ``id`` is never empty. The
    ``session`` value passes through as stored — including ``"unknown"`` on
    adopted/externally-opened legs. ``rMultiple``/``mfe``/``mae`` pass the
    stored values through (``0.0`` when absent, e.g. loop-closed trades) and
    are never computed here.
    """
    ticket_raw = document.get("ticket")
    ticket = str(ticket_raw) if ticket_raw is not None else None
    raw_id = document.get("_id")
    trade_id = ticket if ticket is not None else (str(raw_id) if raw_id is not None else "")
    lifecycle_raw = document.get("lifecycle")
    lifecycle = list(lifecycle_raw) if isinstance(lifecycle_raw, list) else []
    return {
        "id": trade_id,
        "ticket": ticket,
        "direction": document.get("direction"),
        "lots": _stored_float(document.get("lots"), field="lots"),
        "entry": _stored_float(document.get("entry"), field="entry"),
        "exit": _stored_float(document.get("exit"), field="exit"),
        "sl": _stored_float(document.get("sl"), field="sl"),
        "tp": _stored_float(document.get("tp"), field="tp"),
        "openedAt": document.get("openedAt"),
        "closedAt": document.get("closedAt"),
        "pnl": _stored_float(document.get("pnl"), field="pnl"),
        "rMultiple": _stored_float(document.get("rMultiple"), field="rMultiple"),
        "outcome": document.get("outcome"),
        "session": document.get("session"),
        "mfe": _stored_float(document.get("mfe"), field="mfe"),
        "mae": _stored_float(document.get("mae"), field="mae"),
        "closeReason": document.get("closeReason"),
        "agentRunId": document.get("agentRunId"),
        "method": document.get("method"),
        "lifecycle": lifecycle,
        "riskInputs": document.get("riskInputs"),
    }


class TradeLifecycleRepository:
    """Ticket-keyed lifecycle writes and reads over the ``trades`` collection."""

    def __init__(
        self,
        db: MongoDatabase,
        *,
        notifier: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._collection = db[TRADES]
        self._notifier = notifier

    def _emit(self, kind: str, doc: Mapping[str, Any]) -> None:
        """Hand one open/close event to the notifier; never break the write path."""
        if self._notifier is None:
            return
        try:
            self._notifier(kind, doc)
        except Exception:
            logger.warning("Trade notification failed", extra=log_extra(kind=kind))

    async def record_open(
        self,
        ticket: str,
        *,
        symbol: str,
        direction: TradeDirection,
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
        actor: LifecycleActor = "loop",
        reason: str | None = None,
        excursion: float | None = None,
        method: str | None = None,
    ) -> str:
        """Insert the open leg for ``ticket`` and return the inserted id.

        Externally-opened tickets (manual intervention, restart gap) are
        recorded the same way but flagged and opened with an ``adopt`` event
        (plan §7.2). Close-side fields are absent until :meth:`record_close`.

        ``excursion`` is the trailing high-water mark (§2.8): stored on the
        document when provided so a restarted process can reseed trailing
        state instead of restarting from the entry price. ``method`` is the
        strategy method that produced the trade (P2-1); adopted legs leave it
        ``None``.
        """
        kind: LifecycleKind = "adopt" if externally_opened else "open"
        document = {
            "ticket": ticket,
            "symbol": symbol,
            "direction": direction,
            "lots": lots,
            "entry": entry,
            "sl": sl,
            "tp": tp,
            "openedAt": opened_at_ms,
            "session": session,
            "setupId": setup_id,
            "agentRunId": agent_run_id,
            "riskInputs": risk_inputs,
            "status": _OPEN,
            "externallyOpened": externally_opened,
            "method": method,
            "lifecycle": [
                {
                    "timestamp": opened_at_ms,
                    "kind": kind,
                    "actor": actor,
                    "price": entry,
                    "reason": reason,
                    "sl": sl,
                    "tp": tp,
                }
            ],
        }
        if excursion is not None:
            document["excursion"] = excursion
        result = await self._collection.insert_one(document)
        logger.info("Trade leg opened", extra=log_extra(ticket=ticket, symbol=symbol))
        self._emit("open", document)
        return str(result.inserted_id)

    async def append_event(
        self,
        ticket: str,
        *,
        timestamp_ms: int,
        kind: LifecycleKind,
        actor: LifecycleActor,
        price: float | None = None,
        reason: str | None = None,
        sl: float | None = None,
        tp: float | None = None,
    ) -> bool:
        """Append one lifecycle event to an open leg. False when unknown."""
        event = {
            "timestamp": timestamp_ms,
            "kind": kind,
            "actor": actor,
            "price": price,
            "reason": reason,
            "sl": sl,
            "tp": tp,
        }
        result = await self._collection.update_one(
            {"ticket": ticket, "status": _OPEN}, {"$push": {"lifecycle": event}}
        )
        return result.matched_count == 1

    async def record_partial_close(
        self, ticket: str, *, lots: float, timestamp_ms: int, reason: str
    ) -> bool:
        """Set the remaining lots after a manual partial close; False when unknown.

        The remaining volume is broker truth and replaces ``lots`` on the open
        leg, so R and open risk describe what is still open. The closed part's
        P&L is not booked here because MT5 reports it as a separate deal the
        loop does not yet consume. Downstream aggregates must treat the row as
        remainder-only: its ``pnl`` and ``rMultiple`` cover the volume still
        open, not the original size.
        """
        event = {
            "timestamp": timestamp_ms,
            "kind": "note",
            "actor": "broker",
            "price": None,
            "reason": reason,
            "sl": None,
            "tp": None,
        }
        result = await self._collection.update_one(
            {"ticket": ticket, "status": _OPEN},
            {"$set": {"lots": lots}, "$push": {"lifecycle": event}},
        )
        return result.matched_count == 1

    async def record_modify(
        self,
        ticket: str,
        *,
        sl: float,
        tp: float,
        timestamp_ms: int,
        actor: LifecycleActor = "loop",
        reason: str | None = None,
        price: float | None = None,
        excursion: float | None = None,
    ) -> bool:
        """Apply a trailing/BE stop move and append the ``modify`` event.

        Returns False when the ticket has no open leg (already closed or
        never recorded) — callers reconcile first, never blindly insert.
        ``excursion`` refreshes the stored trailing high-water mark (§2.8)
        on the same write when provided.
        """
        event = {
            "timestamp": timestamp_ms,
            "kind": "modify",
            "actor": actor,
            "price": price,
            "reason": reason,
            "sl": sl,
            "tp": tp,
        }
        update: dict[str, Any] = {"$set": {"sl": sl, "tp": tp}, "$push": {"lifecycle": event}}
        if excursion is not None:
            set_clause = update["$set"]
            assert isinstance(set_clause, dict)
            set_clause["excursion"] = excursion
        result = await self._collection.update_one(
            {"ticket": ticket, "status": _OPEN},
            update,
        )
        matched = result.matched_count == 1
        if matched:
            logger.info("Trade leg modified", extra=log_extra(ticket=ticket))
        return matched

    async def save_excursion(self, ticket: str, excursion: float) -> bool:
        """Persist the trailing high-water mark without appending an event.

        Lightweight per-cycle write (§2.8): ``$set`` only, so the
        ``lifecycle`` array is not spammed. False when the ticket has no
        open leg.
        """
        result = await self._collection.update_one(
            {"ticket": ticket, "status": _OPEN}, {"$set": {"excursion": excursion}}
        )
        return result.matched_count == 1

    async def record_close(
        self,
        ticket: str,
        *,
        exit_price: float,
        closed_at_ms: int,
        pnl: float,
        outcome: TradeOutcome,
        close_reason: str,
        r_multiple: float = 0.0,
        mfe: float = 0.0,
        mae: float = 0.0,
        actor: LifecycleActor = "loop",
        reason: str | None = None,
        price: float | None = None,
    ) -> bool:
        """Resolve an open leg: close-side fields plus the ``close`` event.

        Missing tickets resolve to False (resolved via ``deals_by_time`` or
        ``unknown-exit`` by the lifecycle layer, never auto-deleted). Closed
        legs carry every legacy ``TradeDoc`` field and validate as such.
        """
        event = {
            "timestamp": closed_at_ms,
            "kind": "close",
            "actor": actor,
            "price": exit_price if price is None else price,
            "reason": close_reason if reason is None else reason,
            "sl": None,
            "tp": None,
        }
        leg: dict[str, Any] | None = None
        if self._notifier is not None:
            # One extra read only when notifications are on: the close message
            # needs the entry side, which the close arguments do not carry.
            leg = await self._collection.find_one(
                {"ticket": ticket},
                {"direction": 1, "entry": 1, "lots": 1, "symbol": 1, "method": 1},
            )
        result = await self._collection.update_one(
            {"ticket": ticket, "status": _OPEN},
            {
                "$set": {
                    "exit": exit_price,
                    "closedAt": closed_at_ms,
                    "pnl": pnl,
                    "rMultiple": r_multiple,
                    "outcome": outcome,
                    "mfe": mfe,
                    "mae": mae,
                    "closeReason": close_reason,
                    "status": _CLOSED,
                },
                "$push": {"lifecycle": event},
            },
        )
        matched = result.matched_count == 1
        if matched:
            logger.info("Trade leg closed", extra=log_extra(ticket=ticket))
            self._emit(
                "close",
                {
                    **(leg or {}),
                    "ticket": ticket,
                    "exit": exit_price,
                    "pnl": pnl,
                    "rMultiple": r_multiple,
                    "outcome": outcome,
                    "closeReason": close_reason,
                },
            )
        return matched

    async def get_by_ticket(self, ticket: str) -> dict[str, Any] | None:
        """Return one leg by ticket (no ``_id``), or None when unknown."""
        document = await self._collection.find_one({"ticket": ticket})
        if document is None:
            return None
        return _without_id(document)

    async def list_open(self, limit: int = 500) -> list[dict[str, Any]]:
        """Return open legs, oldest first. A non-positive limit yields []."""
        if limit <= 0:
            return []
        cursor = self._collection.find({"status": _OPEN}).sort("openedAt", ASCENDING).limit(limit)
        return [_without_id(doc) for doc in await cursor.to_list(length=limit)]

    async def count_open(self) -> int:
        """Return the number of open legs (the managed-ticket count)."""
        return await self._collection.count_documents({"status": _OPEN})

    async def list_closed(
        self,
        *,
        direction: str | None = None,
        outcome: str | None = None,
        session: str | None = None,
        from_ms: int | None = None,
        to_ms: int | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return newest-first closed trades reshaped to the contract ``Trade``.

        Open legs (``status`` ``"open"``) are excluded; rows without a
        ``status`` (pre-Phase-5 documents) are included. The ``from``/``to``
        window bounds ``closedAt``. A non-positive limit yields [].
        """
        query: dict[str, Any] = {"status": {"$ne": _OPEN}}
        if direction is not None:
            query["direction"] = direction
        if outcome is not None:
            query["outcome"] = outcome
        if session is not None:
            query["session"] = session
        window: dict[str, Any] = {}
        if from_ms is not None:
            window["$gte"] = from_ms
        if to_ms is not None:
            window["$lte"] = to_ms
        if window:
            query["closedAt"] = window
        if limit <= 0:
            return []
        cursor = self._collection.find(query).sort("closedAt", DESCENDING).limit(limit)
        documents = await cursor.to_list(length=limit)
        return [to_contract_trade(doc) for doc in documents]


class EquityCurveRepository:
    """``equity_curve`` writes with ``live|reconciled`` provenance (plan §8)."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[EQUITY_CURVE]

    async def append(self, doc: EquityPointDoc) -> None:
        """Persist one equity-curve document (the engine's writer seam)."""
        await self._collection.insert_one(doc.model_dump(by_alias=True))

    async def record_point(
        self,
        *,
        timestamp_ms: int,
        balance: float,
        equity: float,
        open_exposure: float,
        drawdown_pct: float,
        provenance: EquityProvenance,
    ) -> str:
        """Build, persist, and return the id of one equity-curve sample."""
        doc = EquityPointDoc(
            timestamp=timestamp_ms,
            balance=balance,
            equity=equity,
            openExposure=open_exposure,
            drawdownPct=drawdown_pct,
            provenance=provenance,
        )
        result = await self._collection.insert_one(doc.model_dump(by_alias=True))
        return str(result.inserted_id)

    async def get_latest(
        self, count: int, provenance: EquityProvenance | None = None
    ) -> list[EquityPointDoc]:
        """Return the newest ``count`` samples, oldest first.

        ``provenance`` optionally restricts to ``live`` or ``reconciled``
        points; a non-positive count yields [].
        """
        if count <= 0:
            return []
        query: dict[str, Any] = {} if provenance is None else {"provenance": provenance}
        cursor = self._collection.find(query).sort("timestamp", DESCENDING).limit(count)
        documents = await cursor.to_list(length=count)
        return [EquityPointDoc.model_validate(doc) for doc in reversed(documents)]


class LoopStateRepository:
    """The ``loop_state`` singleton marker (plan §9.1, §11)."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[LOOP_STATE]

    async def get(self) -> LoopStateDoc:
        """Return the stored marker, or model defaults when absent."""
        document = await self._collection.find_one({"_id": LOOP_STATE_ID})
        if document is None:
            return LoopStateDoc()
        return LoopStateDoc.model_validate(document)

    async def save(self, state: LoopStateDoc) -> None:
        """Upsert ``state`` as the singleton loop-state document."""
        await self._collection.update_one(
            {"_id": LOOP_STATE_ID},
            {"$set": state.model_dump(by_alias=True)},
            upsert=True,
        )

    async def last_traded_setup_id(self) -> str | None:
        """Return only ``lastTradedSetupId`` (projection read, review F7).

        The per-scan restart-dedup check needs one string, not a full
        ``LoopStateDoc`` validate; project the field so the hot path stays
        cheap. Missing/unreadable/absent → ``None`` (never raises).
        """
        document = await self._collection.find_one(
            {"_id": LOOP_STATE_ID}, {"lastTradedSetupId": 1}
        )
        if not isinstance(document, Mapping):
            return None
        value = document.get("lastTradedSetupId")
        return value if isinstance(value, str) else None

    async def heartbeat(
        self,
        *,
        heartbeat_ms: int,
        cycle: int,
        active_tickets: Sequence[str],
        in_flight_setup_id: str | None = None,
        in_flight_run_id: str | None = None,
    ) -> LoopStateDoc:
        """Stamp the cycle heartbeat (counters preserved) and return the marker.

        ``None`` in-flight ids clear the previous claim (the run finished);
        counters are only ever changed by the ``record_*`` methods below.
        """
        await self._collection.update_one(
            {"_id": LOOP_STATE_ID},
            {
                "$set": {
                    "heartbeatMs": heartbeat_ms,
                    "cycle": cycle,
                    "activeTickets": list(active_tickets),
                    "inFlightSetupId": in_flight_setup_id,
                    "inFlightRunId": in_flight_run_id,
                }
            },
            upsert=True,
        )
        logger.debug("Loop heartbeat", extra=log_extra(cycle=cycle))
        return await self.get()

    async def record_skip(self, count: int = 1) -> LoopStateDoc:
        """Increment the setup-skip counter and return the marker."""
        await self._collection.update_one(
            {"_id": LOOP_STATE_ID}, {"$inc": {"skipCount": count}}, upsert=True
        )
        return await self.get()

    async def record_traded_setup(self, setup_id: str, at_ms: int) -> LoopStateDoc:
        """Persist the newest traded setup id + wall-clock ms (restart dedup).

        A single ``$set`` on the singleton; every other field (heartbeat,
        counters, active tickets) is preserved. ``heartbeat`` writes a fixed
        key set that does not include these fields, so it never clobbers them.
        """
        await self._collection.update_one(
            {"_id": LOOP_STATE_ID},
            {"$set": {"lastTradedSetupId": setup_id, "lastTradedAtMs": at_ms}},
            upsert=True,
        )
        return await self.get()

    async def record_parity_mismatch(self, count: int = 1) -> LoopStateDoc:
        """Increment the bar-parity-mismatch counter and return the marker."""
        await self._collection.update_one(
            {"_id": LOOP_STATE_ID}, {"$inc": {"parityMismatchCount": count}}, upsert=True
        )
        return await self.get()


__all__ = [
    "EquityCurveRepository",
    "EquityProvenance",
    "KNOWN_TRADE_SESSIONS",
    "LifecycleActor",
    "LifecycleKind",
    "LoopStateRepository",
    "TRADE_DIRECTIONS",
    "TRADE_OUTCOMES",
    "TradeDirection",
    "TradeLifecycleRepository",
    "TradeOutcome",
    "to_contract_trade",
]
