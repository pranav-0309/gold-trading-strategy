"""Trade lifecycle management for the live loop (Phase 5 plan §7.2).

Per-cycle reconcile + manage pass over MT5 positions vs the open-leg ``trades``
mirror (the broker owns truth; the database is the audit mirror):

* **New fills** (ticket in MT5, no open leg) → adopted as
  ``externally-opened`` legs with a warning log: managed like strategy trades
  but flagged, never silently absorbed as strategy trades.
* **Missing tickets** (open leg, absent in MT5) → resolved via
  ``deals_by_time`` history (exit price/time/PnL from the matching deal) or as
  ``unknown-exit`` when history has no match — loud, counted, never deleted.
* **Trailing/BE** — the Phase 3 ``risk/trailing.py`` pure calculator drives
  ``modify_position`` 1:1; intended vs applied SL is logged and widening
  (loosening) is never applied.
* **SL/TP server-side reliance** — anything the broker reports closed is
  resolved through the missing-ticket path; the loop never holds through it.
* **Time exits** — the Phase 3 weekend-flatten predicate market-closes every
  managed ticket once ``weekendFlatTimeGMT`` passes (actor ``weekend``); the
  roadmap 3.3 time stop market-closes a leg once it has been open
  ``time_stop_bars`` closed M15 bars (actor ``loop``, reason ``time-stop``).
* **Kill-switch** — an observed pause flattens everything via
  ``close_position`` (actor ``kill-switch``); entries halt elsewhere, this
  module only flattens.

Every transition appends to the ticket's ``lifecycle`` array with timestamp,
actor (``loop``/``broker``/``operator``/``weekend``/``kill-switch``), price,
and reason — the full lifecycle the trade-detail view renders.

Excursion persistence (review §2.8): the trailing high-water mark used to
live only in ``LifecycleManager._excursion`` and reset to the entry price on
every restart, understating MFE for resumed legs until price re-exceeded the
mark. It is now stored on the leg document itself (``excursion`` key): adopt
writes seed it via ``record_open``, each trail cycle refreshes it via the
lightweight ``TradeStore.save_excursion`` (``$set`` only — the ``lifecycle``
array is not spammed), and resumed legs reseed ``_excursion`` from the stored
value instead of the entry price.

Hard rules (plan §4): this module *calls* ``app/risk/trailing.py`` and
``app/risk/session.py`` but never modifies them; broker access only via the
``BrokerClient`` protocol; no ``MetaTrader5``/``timesfm``/``torch``/
``langgraph`` imports. Persistence goes through the :class:`TradeStore`
protocol, so the scheduler wires the Mongo ``TradeLifecycleRepository``
while tests use :class:`InMemoryTradeStore` with a scripted ``FakeBroker``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from app.broker.base import Bar, BrokerClient, BrokerError, PositionData
from app.live.cooldown import LossCooldown
from app.live.events import EventPublisher, emit_position_update, leg_to_contract_position
from app.live.exit_judge import (
    ExitBounds,
    ExitDecision,
    ExitJudge,
    apply_decision,
    build_state,
    deterministic_action,
)
from app.logging_setup import log_extra
from app.risk.session import session_for_timestamp, should_flatten
from app.risk.trailing import compute_trailing_stop
from app.session_transition.strategy import ST_METHOD

logger = logging.getLogger(__name__)

TradeDirection = Literal["long", "short"]
LifecycleActor = Literal["loop", "broker", "operator", "weekend", "kill-switch"]
LifecycleKind = Literal["open", "modify", "close", "adopt", "reconcile", "note"]
TradeOutcome = Literal["win", "loss", "breakeven"]

#: Optional M15 bar reader: ``(symbol, from_ms, to_ms) -> bars`` for MAE/MFE.
BarsReader = Callable[[str, int, int], Awaitable[Sequence[Bar]]]

#: M15 bar length in milliseconds — the time-stop tick and the MAE/MFE overlap test.
M15_MS = 15 * 60 * 1000


class TradeStore(Protocol):
    """The persistence seam the lifecycle manager writes through.

    The Mongo ``TradeLifecycleRepository`` satisfies this structurally;
    tests inject :class:`InMemoryTradeStore`.
    """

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
        """Insert the open leg for ``ticket`` and return the inserted id."""
        ...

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
        ...

    async def record_partial_close(
        self, ticket: str, *, lots: float, timestamp_ms: int, reason: str
    ) -> bool:
        """Set the leg's remaining lots after a manual partial close; False when unknown."""
        ...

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
        """Apply a trailing/BE stop move and append the ``modify`` event."""
        ...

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
        """Resolve an open leg: close-side fields plus the ``close`` event."""
        ...

    async def get_by_ticket(self, ticket: str) -> dict[str, Any] | None:
        """Return one leg by ticket, or None when unknown."""
        ...

    async def list_open(self, limit: int = 500) -> list[dict[str, Any]]:
        """Return open legs, oldest first."""
        ...

    async def save_excursion(self, ticket: str, excursion: float) -> bool:
        """Persist the trailing high-water mark without appending an event."""
        ...


class InMemoryTradeStore:
    """In-memory :class:`TradeStore` for tests and dry runs (no Mongo)."""

    def __init__(self) -> None:
        self._legs: dict[str, dict[str, Any]] = {}
        self._seq = 0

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
        kind: LifecycleKind = "adopt" if externally_opened else "open"
        self._legs[ticket] = {
            "ticket": ticket,
            "symbol": symbol,
            "direction": direction,
            "lots": lots,
            "entry": entry,
            "sl": sl,
            "tp": tp,
            # Entry-time stop (#4): the risk basis for rMultiple. ``sl`` is the
            # working stop BE/trailing may move; this key is frozen at open.
            "initialSl": sl,
            "openedAt": opened_at_ms,
            "session": session,
            "setupId": setup_id,
            "agentRunId": agent_run_id,
            "method": method,
            "riskInputs": risk_inputs,
            "status": "open",
            "externallyOpened": externally_opened,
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
            self._legs[ticket]["excursion"] = excursion
        self._seq += 1
        return f"mem-{self._seq}"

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
        leg = self._legs.get(ticket)
        if leg is None or leg.get("status") != "open":
            return False
        events = leg["lifecycle"]
        assert isinstance(events, list)
        events.append(
            {
                "timestamp": timestamp_ms,
                "kind": kind,
                "actor": actor,
                "price": price,
                "reason": reason,
                "sl": sl,
                "tp": tp,
            }
        )
        return True

    async def record_partial_close(
        self, ticket: str, *, lots: float, timestamp_ms: int, reason: str
    ) -> bool:
        leg = self._legs.get(ticket)
        if leg is None or leg.get("status") != "open":
            return False
        leg["lots"] = lots
        events = leg["lifecycle"]
        assert isinstance(events, list)
        events.append(
            {
                "timestamp": timestamp_ms,
                "kind": "note",
                "actor": "broker",
                "price": None,
                "reason": reason,
                "sl": None,
                "tp": None,
            }
        )
        return True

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
        leg = self._legs.get(ticket)
        if leg is None or leg.get("status") != "open":
            return False
        leg["sl"] = sl
        leg["tp"] = tp
        if excursion is not None:
            leg["excursion"] = excursion
        events = leg["lifecycle"]
        assert isinstance(events, list)
        events.append(
            {
                "timestamp": timestamp_ms,
                "kind": "modify",
                "actor": actor,
                "price": price,
                "reason": reason,
                "sl": sl,
                "tp": tp,
            }
        )
        return True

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
        leg = self._legs.get(ticket)
        if leg is None or leg.get("status") != "open":
            return False
        leg["exit"] = exit_price
        leg["closedAt"] = closed_at_ms
        leg["pnl"] = pnl
        leg["rMultiple"] = r_multiple
        leg["outcome"] = outcome
        leg["mfe"] = mfe
        leg["mae"] = mae
        leg["closeReason"] = close_reason
        leg["status"] = "closed"
        events = leg["lifecycle"]
        assert isinstance(events, list)
        events.append(
            {
                "timestamp": closed_at_ms,
                "kind": "close",
                "actor": actor,
                "price": exit_price if price is None else price,
                "reason": close_reason if reason is None else reason,
                "sl": None,
                "tp": None,
            }
        )
        return True

    async def get_by_ticket(self, ticket: str) -> dict[str, Any] | None:
        leg = self._legs.get(ticket)
        if leg is None:
            return None
        return {**leg, "lifecycle": list(leg["lifecycle"])}

    async def save_excursion(self, ticket: str, excursion: float) -> bool:
        """Persist the trailing high-water mark without appending an event."""
        leg = self._legs.get(ticket)
        if leg is None or leg.get("status") != "open":
            return False
        leg["excursion"] = excursion
        return True

    async def list_open(self, limit: int = 500) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        open_legs = [leg for leg in self._legs.values() if leg.get("status") == "open"]
        open_legs.sort(key=lambda leg: (leg.get("openedAt", 0), str(leg.get("ticket"))))
        result: list[dict[str, Any]] = []
        for leg in open_legs[:limit]:
            result.append({**leg, "lifecycle": list(leg["lifecycle"])})
        return result


@dataclass(frozen=True, slots=True)
class LifecycleConfig:
    """Tuning for :class:`LifecycleManager` (defaults mirror Phase 3 risk)."""

    trailing_enabled: bool = True
    atr_trail_multiplier: float = 2.0
    break_even_buffer_points: float = 10.0
    point: float = 0.01
    weekend_flat_time: str = "20:30"
    deals_lookback_ms: int = 7 * 24 * 3600 * 1000
    #: Per-ticket retry backoff after a flatten close failure (broker closed /
    #: IPC fault). One note per window instead of one per 5s poll.
    flatten_retry_backoff_ms: int = 15 * 60 * 1000
    #: Roadmap 3.3 time stop: market-close a managed position once it has been
    #: open for this many **closed M15 bars** (the backtest's ``bars_held``
    #: counter). ``None`` disables it (pre-3.3 behaviour). Wired from
    #: ``StrategyParams.time_stop_bars`` so live matches the backtest default.
    time_stop_bars: int | None = None
    #: P2-1 conditional time stop: at the base deadline, hold only when the
    #: current R reaches ``time_stop_hold_min_r``; otherwise close. A held trade
    #: gets the single extended deadline. Both ``None`` = unconditional ts16.
    time_stop_hold_min_r: float | None = None
    time_stop_extended_bars: int | None = None
    #: Near-target give-back exit: once price is within ``tp_giveback_arm_r``
    #: of the take profit, close when it retraces ``tp_giveback_r`` from the
    #: best print. Both ``None`` = disabled. Closes only; never moves a stop.
    tp_giveback_arm_r: float | None = None
    tp_giveback_r: float | None = None

    def __post_init__(self) -> None:
        if self.flatten_retry_backoff_ms < 0:
            raise ValueError(
                f"flatten_retry_backoff_ms must be >= 0, got {self.flatten_retry_backoff_ms}"
            )
        if self.tp_giveback_arm_r is not None and self.tp_giveback_arm_r < 0.0:
            raise ValueError(
                f"tp_giveback_arm_r must be >= 0 when set, got {self.tp_giveback_arm_r}"
            )
        if self.tp_giveback_r is not None and self.tp_giveback_r <= 0.0:
            raise ValueError(f"tp_giveback_r must be > 0 when set, got {self.tp_giveback_r}")
        if self.time_stop_hold_min_r is not None and self.time_stop_hold_min_r < 0.0:
            raise ValueError(
                f"time_stop_hold_min_r must be >= 0 when set, got {self.time_stop_hold_min_r}"
            )
        if (self.time_stop_hold_min_r is None) != (self.time_stop_extended_bars is None):
            raise ValueError(
                "time_stop_hold_min_r and time_stop_extended_bars must be set together"
            )
        if (
            self.time_stop_bars is not None
            and self.time_stop_extended_bars is not None
            and self.time_stop_extended_bars <= self.time_stop_bars
        ):
            raise ValueError(
                "time_stop_extended_bars must exceed time_stop_bars, got "
                f"{self.time_stop_extended_bars} <= {self.time_stop_bars}"
            )


@dataclass(frozen=True, slots=True)
class CycleResult:
    """Outcome of one lifecycle pass, ticket-keyed for audit and tests."""

    adopted: tuple[str, ...] = ()
    broker_closed: tuple[str, ...] = ()
    unknown_exits: tuple[str, ...] = ()
    modified: tuple[str, ...] = ()
    weekend_closed: tuple[str, ...] = ()
    kill_closed: tuple[str, ...] = ()
    time_closed: tuple[str, ...] = ()
    held: tuple[str, ...] = ()
    widening_skipped: tuple[str, ...] = ()
    modify_failures: tuple[str, ...] = ()
    partial_closed: tuple[str, ...] = ()


def _outcome(pnl: float) -> TradeOutcome:
    if pnl > 0:
        return "win"
    if pnl < 0:
        return "loss"
    return "breakeven"


def _entry_atr(leg: Mapping[str, Any]) -> float | None:
    direct = leg.get("entryAtr", leg.get("entry_atr"))
    if isinstance(direct, (int, float)) and direct > 0:
        return float(direct)
    risk_inputs = leg.get("riskInputs")
    if isinstance(risk_inputs, Mapping):
        for key in ("entryAtr", "entry_atr", "entryATR", "atr"):
            value = risk_inputs.get(key)
            if isinstance(value, (int, float)) and value > 0:
                return float(value)
    return None


def _sl_distance(leg: Mapping[str, Any]) -> float | None:
    risk_inputs = leg.get("riskInputs")
    if isinstance(risk_inputs, Mapping):
        for key in ("slDistance", "sl_distance"):
            value = risk_inputs.get(key)
            if isinstance(value, (int, float)) and value > 0:
                return float(value)
    return None


def _entry_sl(leg: Mapping[str, Any]) -> float | None:
    """Return the entry-time stop price, or None when genuinely unknown.

    Reads the frozen ``initialSl`` first (recorded at open since #4), then the
    opening lifecycle event's ``sl`` (legs opened before ``initialSl`` existed),
    then the top-level ``sl`` as a last resort. Never the moved working stop
    once ``initialSl``/an open event is present.
    """
    direct = leg.get("initialSl", leg.get("initial_sl"))
    if isinstance(direct, (int, float)) and not isinstance(direct, bool):
        return float(direct)
    events = leg.get("lifecycle")
    if isinstance(events, list):
        for event in events:
            if not isinstance(event, Mapping):
                continue
            if event.get("kind") in ("open", "adopt"):
                sl = event.get("sl")
                if isinstance(sl, (int, float)) and not isinstance(sl, bool):
                    return float(sl)
                break
    fallback = leg.get("sl")
    if isinstance(fallback, (int, float)) and not isinstance(fallback, bool):
        return float(fallback)
    return None


def _number(value: Any) -> float:
    """Return ``value`` as float when it is a stored number, else ``0.0``."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return 0.0


def _direction(leg: Mapping[str, Any]) -> TradeDirection:
    """Return the leg's direction, defaulting to ``long`` when unreadable."""
    return "short" if leg.get("direction") == "short" else "long"


class LifecycleManager:
    """Per-cycle reconcile + trailing/BE + time/kill closes (plan §7.2)."""

    def __init__(
        self,
        store: TradeStore,
        broker: BrokerClient,
        *,
        config: LifecycleConfig | None = None,
        broadcaster: EventPublisher | None = None,
        bars_fn: BarsReader | None = None,
        contract_size: float | None = None,
        decision_log: Any | None = None,
        cooldown: LossCooldown | None = None,
        exit_judge: ExitJudge | None = None,
        exit_judge_settings_fn: Callable[[], Any] | None = None,
        judge_usage_fn: Callable[[Mapping[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self._store = store
        self._broker = broker
        self._config = config if config is not None else LifecycleConfig()
        self._broadcaster = broadcaster
        self._bars_fn = bars_fn
        self._contract_size = contract_size
        self._decision_log = decision_log
        self._cooldown = cooldown
        self._exit_judge = exit_judge
        self._exit_judge_settings_fn = exit_judge_settings_fn
        self._judge_usage_fn = judge_usage_fn
        #: One judge call per actual M15 bar, and the latest answer per ticket.
        self._last_judged_bars: dict[str, int] = {}
        #: Applied live action per ticket for the current bar, so the next 5s
        #: poll does not undo a Jev hold with the deterministic close.
        self._last_judged_action: dict[str, str] = {}
        self._last_exit_decision: dict[str, ExitDecision] = {}
        self._excursion: dict[str, float] = {}
        #: ticket -> earliest next flatten retry (Unix ms). Prevents the 5s
        #: loop from appending a "Market closed" note on every poll.
        self._flatten_retry_at: dict[str, int] = {}
        #: Tickets already warned about a time-stop bar-read fallback; one
        #: warning per ticket, not one per 5s poll.
        self._time_stop_fallback_warned: set[str] = set()
        #: Tickets whose base time stop decided to hold to the extended bar.
        #: In-memory: after a restart an extended trade may be closed at the
        #: next poll if its current R is below the hold threshold (conservative).
        self._time_stop_extended: set[str] = set()

    @property
    def config(self) -> LifecycleConfig:
        """Return the active lifecycle configuration."""
        return self._config

    def excursion_for(self, ticket: str) -> float | None:
        """Return the tracked excursion for ``ticket``, if any."""
        return self._excursion.get(ticket)

    async def run_cycle(
        self,
        *,
        prices: Mapping[str, tuple[float, float]],
        now_ms: int,
        now_utc: datetime,
        paused: bool = False,
        equity: float = 0.0,
    ) -> CycleResult:
        """Reconcile then manage every ticket; never leaves one unmanaged.

        Step order: adopt new fills → resolve missing tickets via history →
        kill-switch flatten → weekend flatten → trailing/BE pass. Broker
        read failures (``positions``/``deals_by_time``) propagate to the
        scheduler's taxonomy handling; per-ticket modify/close failures are
        logged, noted on the leg, and retried next cycle.

        When a broadcaster was wired at construction, every lifecycle
        transition (adopt/modify/close/flatten) emits one contract
        ``position_update`` over the existing broadcaster; quiet cycles
        (holds only) emit nothing. Emission never raises into the caller.
        """
        positions = await self._broker.positions()
        broker_by_ticket = {str(position.ticket): position for position in positions}

        adopted = await self._adopt_new_fills(broker_by_ticket, prices, now_ms=now_ms)

        legs = await self._store.list_open()
        legs_by_ticket = {str(leg.get("ticket")): leg for leg in legs}
        partial_closed: list[str] = []
        # A manual partial close leaves the ticket live at a smaller volume: the
        # broker volume is truth, so record the remainder before anything reads
        # lots. Never invents a partial close and never handles a growing one.
        for ticket, leg in legs_by_ticket.items():
            position = broker_by_ticket.get(ticket)
            if position is None:
                continue
            leg_lots = _number(leg.get("lots"))
            if leg_lots <= 0:
                continue
            volume = _number(position.volume)
            if not math.isfinite(volume) or volume <= 0:
                continue
            if volume >= leg_lots - 1e-9:
                continue
            try:
                recorded = await self._store.record_partial_close(
                    ticket,
                    lots=volume,
                    timestamp_ms=now_ms,
                    reason=(f"partial-close: broker volume {volume:g} < leg lots {leg_lots:g}"),
                )
            except Exception:
                logger.warning(
                    "Partial-close reconcile failed; leg volume unchanged",
                    extra=log_extra(ticket=ticket),
                    exc_info=True,
                )
                continue
            if not recorded:
                logger.warning(
                    "Partial-close reconcile found no open leg",
                    extra=log_extra(ticket=ticket),
                )
                continue
            leg["lots"] = volume
            partial_closed.append(ticket)
            logger.warning(
                "Partial close reconciled",
                extra=log_extra(ticket=ticket, lots=volume),
            )
        broker_closed: list[str] = []
        unknown_exits: list[str] = []
        for ticket, leg in legs_by_ticket.items():
            if ticket not in broker_by_ticket:
                resolved = await self._resolve_missing(ticket, leg, now_ms=now_ms)
                if resolved == "deal":
                    broker_closed.append(ticket)
                elif resolved == "unknown":
                    unknown_exits.append(ticket)
                # "retry" (history unreadable) stays open for the next cycle.

        managed = await self._managed_positions(broker_by_ticket)

        if paused:
            kill_closed = await self._flatten(
                managed,
                prices,
                now_ms=now_ms,
                actor="kill-switch",
                close_reason="kill-switch",
                legs=legs_by_ticket,
            )
            result = CycleResult(
                adopted=tuple(adopted),
                broker_closed=tuple(broker_closed),
                unknown_exits=tuple(unknown_exits),
                kill_closed=tuple(kill_closed),
                partial_closed=tuple(partial_closed),
            )
            await self._maybe_emit_positions(result, broker_by_ticket, prices, equity=equity)
            return result

        if should_flatten(now_utc, flat_time=self._flat_time()):
            weekend_closed = await self._flatten(
                managed,
                prices,
                now_ms=now_ms,
                actor="weekend",
                close_reason="weekend-flatten",
                legs=legs_by_ticket,
            )
            result = CycleResult(
                adopted=tuple(adopted),
                broker_closed=tuple(broker_closed),
                unknown_exits=tuple(unknown_exits),
                weekend_closed=tuple(weekend_closed),
                partial_closed=tuple(partial_closed),
            )
            await self._maybe_emit_positions(result, broker_by_ticket, prices, equity=equity)
            return result

        modified: list[str] = []
        held: list[str] = []
        widening_skipped: list[str] = []
        modify_failures: list[str] = []
        time_closed: list[str] = []
        open_map = {str(leg.get("ticket")): leg for leg in await self._store.list_open()}
        for position in managed:
            ticket = str(position.ticket)
            current_leg = open_map.get(ticket)
            if current_leg is None:  # Closed between reads; next cycle resolves it.
                continue
            current_price = self._current_price(position, prices)
            bars_held = await self._time_stop_bars_held(current_leg, now_ms)
            close, bars_held, r_now, mark_extended = await self._time_stop_decision(
                current_leg, now_ms, current_price, bars_held=bars_held
            )
            judge_closed = False
            floor_closed = False
            settings = (
                self._exit_judge_settings_fn() if self._exit_judge_settings_fn is not None else None
            )
            mode = getattr(settings, "exitJudgeMode", "off") if settings is not None else "off"
            max_bars = int(getattr(settings, "exitJudgeMaxBars", 32))
            if mode == "live" and bars_held is not None and bars_held > max_bars:
                close = True
            cached_action = (
                self._last_judged_action.get(ticket)
                if mode == "live" and self._last_judged_bars.get(ticket) == bars_held
                else None
            )
            if cached_action == "close":
                close, judge_closed = True, True
            elif cached_action == "hold":
                close, mark_extended = False, False
            if (
                mode in ("shadow", "live")
                and self._exit_judge is not None
                # ST legs exit only at TP / SL / the strategy's own time exit.
                and current_leg.get("method") != ST_METHOD
                and current_price is not None
                and bars_held is not None
                and 0 < bars_held <= max_bars
                and self._last_judged_bars.get(ticket) != bars_held
            ):
                window = await self._bars_window(current_leg, now_ms)
                quote = prices.get(str(current_leg.get("symbol", "")))
                spread = abs(quote[1] - quote[0]) if quote is not None else 0.0
                state = build_state(
                    leg=current_leg,
                    current_price=current_price,
                    bars=window,
                    bars_held=bars_held,
                    time_stop_bars=self._config.time_stop_bars,
                    now_ms=now_ms,
                    spread=spread,
                )
                state_hash = hashlib.sha256(
                    json.dumps(state, sort_keys=True, default=str).encode()
                ).hexdigest()[:16]
                decision = await self._exit_judge.decide(state)
                self._last_judged_bars[ticket] = bars_held
                if decision is not None:
                    self._last_exit_decision[ticket] = decision
                bounds = self._exit_bounds(settings)
                floor_closed = r_now is not None and r_now < bounds.loss_floor_r
                judged = apply_decision(decision, bars_held=bars_held, r_now=r_now, bounds=bounds)
                if self._judge_usage_fn is not None:
                    try:
                        await self._judge_usage_fn(
                            {
                                "ticket": ticket,
                                "setupId": current_leg.get("setupId"),
                                "model": None if decision is None else decision.model,
                                "action": None if decision is None else decision.action,
                                "judged": judged,
                                "latencyMs": None if decision is None else decision.latency_ms,
                                "costUsd": None if decision is None else decision.cost_usd,
                                "promptTokens": 0 if decision is None else decision.input_tokens,
                                "holdProbability": (
                                    None if decision is None else decision.hold_probability
                                ),
                                "closeProbability": (
                                    None if decision is None else decision.close_probability
                                ),
                                "extendProbability": (
                                    None if decision is None else decision.extend_probability
                                ),
                                "confidence": None if decision is None else decision.confidence,
                                "barsHeld": bars_held,
                                "rNow": r_now,
                                "stateHash": state_hash,
                                "state": state,
                                "timestamp": now_ms,
                            }
                        )
                    except Exception:
                        logger.warning(
                            "Exit judge usage log failed",
                            extra=log_extra(ticket=ticket),
                            exc_info=True,
                        )
                deterministic, det_extended = deterministic_action(
                    bars_held=bars_held,
                    r_now=r_now,
                    base_bars=self._config.time_stop_bars or 16,
                    extended_bars=self._config.time_stop_extended_bars,
                    hold_min_r=self._config.time_stop_hold_min_r,
                    already_extended=ticket in self._time_stop_extended,
                )
                logger.info(
                    "Exit judge decision",
                    extra=log_extra(
                        ticket=ticket,
                        setup_id=current_leg.get("setupId"),
                        mode=mode,
                        bars_held=bars_held,
                        r_now=r_now,
                        action=None if decision is None else decision.action,
                        confidence=None if decision is None else decision.confidence,
                        hold_probability=(None if decision is None else decision.hold_probability),
                        close_probability=(
                            None if decision is None else decision.close_probability
                        ),
                        judged=judged,
                        deterministic=deterministic,
                        state_hash=state_hash,
                        latency_ms=None if decision is None else decision.latency_ms,
                        cost_usd=None if decision is None else decision.cost_usd,
                        model=None if decision is None else decision.model,
                    ),
                )
                if mode == "live":
                    self._last_judged_action[ticket] = judged
                    if judged == "close":
                        close, judge_closed = True, True
                    elif judged == "hold":
                        close, mark_extended = False, False
                    else:
                        close, mark_extended = (
                            deterministic == "close",
                            det_extended,
                        )
            if mark_extended and ticket not in self._time_stop_extended:
                self._time_stop_extended.add(ticket)
                await self._store.append_event(
                    ticket,
                    timestamp_ms=now_ms,
                    kind="note",
                    actor="loop",
                    price=current_price,
                    reason=(
                        f"time-stop extended at bar {bars_held}: "
                        f"r={r_now:.2f} >= {self._config.time_stop_hold_min_r:.2f}"
                        if r_now is not None
                        else f"time-stop extended at bar {bars_held}"
                    ),
                )
            if close:
                # Roadmap 3.3: time stop is the first management action — a
                # timed-out position is market-closed, not trailed.
                closed = await self._flatten(
                    [position],
                    prices,
                    now_ms=now_ms,
                    actor="loop",
                    close_reason=(
                        ("loss-floor" if floor_closed else "exit-judge")
                        if judge_closed
                        else "time-stop"
                    ),
                    legs=open_map,
                )
                time_closed.extend(closed)
                continue
            outcome = await self._trail_one(position, current_leg, prices, now_ms=now_ms)
            if self._tp_give_back(position, current_leg, prices):
                closed = await self._flatten(
                    [position],
                    prices,
                    now_ms=now_ms,
                    actor="loop",
                    close_reason="tp-giveback",
                    legs=open_map,
                )
                time_closed.extend(closed)
                continue
            if outcome == "modified":
                modified.append(ticket)
            elif outcome == "widening":
                widening_skipped.append(ticket)
            elif outcome == "failure":
                modify_failures.append(ticket)
            else:
                held.append(ticket)
        result = CycleResult(
            adopted=tuple(adopted),
            broker_closed=tuple(broker_closed),
            unknown_exits=tuple(unknown_exits),
            modified=tuple(modified),
            held=tuple(held),
            widening_skipped=tuple(widening_skipped),
            modify_failures=tuple(modify_failures),
            time_closed=tuple(time_closed),
            partial_closed=tuple(partial_closed),
        )
        await self._maybe_emit_positions(result, broker_by_ticket, prices, equity=equity)
        return result

    async def _maybe_emit_positions(
        self,
        result: CycleResult,
        broker_by_ticket: dict[str, PositionData],
        prices: Mapping[str, tuple[float, float]],
        *,
        equity: float,
    ) -> None:
        """Emit one contract ``position_update`` when the cycle transitioned.

        Quiet cycles (holds, widening-skips, modify-failures only) emit
        nothing. Never raises: emission is observability, not lifecycle truth.
        """
        if self._broadcaster is None:
            return
        if not (
            result.adopted
            or result.broker_closed
            or result.unknown_exits
            or result.modified
            or result.weekend_closed
            or result.kill_closed
            or result.time_closed
            or result.partial_closed
        ):
            return
        try:
            open_legs = await self._store.list_open()
            positions: list[dict[str, Any]] = []
            for leg in open_legs:
                ticket = str(leg.get("ticket", ""))
                symbol = str(leg.get("symbol", ""))
                direction = leg.get("direction", "long")
                quote = prices.get(symbol)
                entry_raw = leg.get("entry", 0.0)
                entry = float(entry_raw) if isinstance(entry_raw, (int, float)) else 0.0
                if quote is None:
                    current = entry
                else:
                    bid, ask = quote
                    current = bid if direction == "long" else ask
                broker_position = broker_by_ticket.get(ticket)
                pnl = 0.0
                if broker_position is not None:
                    pnl = float(broker_position.profit) + float(broker_position.swap)
                positions.append(
                    leg_to_contract_position(leg, current_price=current, pnl=pnl, equity=equity)
                )
            positions.sort(key=lambda item: str(item.get("id", "")))
            emit_position_update(self._broadcaster, positions)
        except Exception:
            logger.warning("Lifecycle position emission skipped", exc_info=True)

    def _flat_time(self) -> str:
        """Return the ``HH:MM`` flatten time (RiskConfig may append a label)."""
        token = self._config.weekend_flat_time.split()
        return token[0] if token else "20:30"

    async def _time_stop_bars_held(self, leg: Mapping[str, Any], now_ms: int) -> int | None:
        """Return the actual closed M15 bars since ``openedAt``.

        Counts closed bars from the stored-bar reader instead of M15 clock
        boundaries: the broker has a daily 21:00-22:00 UTC gap, so a wall-clock
        counter fires ~4 bars early and does not match the backtest's
        ``bars_held``. A bar counts when it opened at/after ``openedAt`` and
        closed at/before ``now_ms``.

        The wall-clock count is a safe upper bound (actual <= wall): below the
        base it returns early without touching the reader. If the reader is
        missing, raises, or returns an empty window, the wall-clock count is the
        fallback so a position is never left unmanaged. A raising/empty read
        warns once per ticket (a missing reader is silent). A mid-bar entry
        excludes its partial entry bar, so it may fire up to one M15 later than
        the old wall-clock counter — matching the backtest's ``bars_held``.
        """
        base = self._config.time_stop_bars
        if base is None:
            return None
        opened_raw = leg.get("openedAt")
        if not isinstance(opened_raw, int) or isinstance(opened_raw, bool):
            return None
        wall_bars = (now_ms // M15_MS) - (opened_raw // M15_MS)
        if wall_bars < base:
            return wall_bars

        ticket = str(leg.get("ticket", ""))
        symbol_raw = leg.get("symbol")
        symbol = symbol_raw if isinstance(symbol_raw, str) and symbol_raw else None
        if self._bars_fn is None or symbol is None:
            return wall_bars
        bars: Sequence[Bar] | None = None
        for attempt in range(2):
            try:
                bars = await self._bars_fn(symbol, opened_raw, now_ms)
                break
            except Exception:
                if attempt == 0:
                    continue  # one retry before losing the bar-count guard
                if ticket not in self._time_stop_fallback_warned:
                    logger.warning(
                        "Time-stop bar read failed; falling back to wall clock",
                        extra=log_extra(ticket=ticket, symbol=symbol),
                    )
                    self._time_stop_fallback_warned.add(ticket)
                return wall_bars
        if not bars:
            if ticket not in self._time_stop_fallback_warned:
                logger.warning(
                    "Time-stop bar window empty; falling back to wall clock",
                    extra=log_extra(ticket=ticket, symbol=symbol),
                )
                self._time_stop_fallback_warned.add(ticket)
            return wall_bars

        actual_bars = sum(
            1
            for bar in bars
            if bar.time * 1000 >= opened_raw and bar.time * 1000 + M15_MS <= now_ms
        )
        self._time_stop_fallback_warned.discard(ticket)
        return actual_bars

    async def _time_stop_due(self, leg: Mapping[str, Any], now_ms: int) -> bool:
        """True when the unconditional base deadline is reached (P0-2)."""
        bars = await self._time_stop_bars_held(leg, now_ms)
        limit = self._config.time_stop_bars
        return bars is not None and limit is not None and bars >= limit

    def _r_now(self, leg: Mapping[str, Any], current_price: float | None) -> float | None:
        """Return current R from the entry-time stop basis, or None."""
        if current_price is None:
            return None
        entry = _number(leg.get("entry"))
        sl = _entry_sl(leg)
        if sl is None or entry <= 0:
            return None
        risk = abs(entry - sl)
        if risk <= 0:
            return None
        if _direction(leg) == "long":
            return (current_price - entry) / risk
        return (entry - current_price) / risk

    async def _time_stop_decision(
        self,
        leg: Mapping[str, Any],
        now_ms: int,
        current_price: float | None,
        *,
        bars_held: int | None = None,
    ) -> tuple[bool, int, float | None, bool]:
        """Return ``(close, bars_held, r_now, mark_extended)`` for P2-1."""
        base = self._config.time_stop_bars
        bars = bars_held if bars_held is not None else await self._time_stop_bars_held(leg, now_ms)
        if base is None or bars is None:
            return (False, 0, None, False)
        ticket = str(leg.get("ticket", ""))
        r_now = self._r_now(leg, current_price)
        if ticket in self._time_stop_extended:
            extended = self._config.time_stop_extended_bars
            return (extended is not None and bars >= extended, bars, r_now, False)
        if bars < base:
            return (False, bars, r_now, False)
        hold = self._config.time_stop_hold_min_r
        extended = self._config.time_stop_extended_bars
        if hold is not None and extended is not None and r_now is not None and r_now >= hold:
            return (False, bars, r_now, True)
        return (True, bars, r_now, False)

    async def _bars_window(self, leg: Mapping[str, Any], now_ms: int) -> Sequence[Bar]:
        """Read the leg's **closed** M15 window for the judge state; never raises."""
        opened = leg.get("openedAt")
        symbol = leg.get("symbol")
        if (
            not isinstance(opened, int)
            or isinstance(opened, bool)
            or not isinstance(symbol, str)
            or not symbol
            or self._bars_fn is None
        ):
            return ()
        try:
            bars = await self._bars_fn(symbol, opened, now_ms)
        except Exception:
            return ()
        return tuple(bar for bar in bars if bar.time * 1000 + M15_MS <= now_ms)

    def _exit_bounds(self, settings: Any | None) -> ExitBounds:
        """Build the hard bounds from the live RiskConfig (defaults when unset)."""
        return ExitBounds(
            base_bars=self._config.time_stop_bars or 16,
            min_bars=int(getattr(settings, "exitJudgeMinBars", 2)),
            max_bars=int(getattr(settings, "exitJudgeMaxBars", 32)),
            loss_grace_bars=int(getattr(settings, "exitJudgeLossGraceBars", 8)),
            profit_floor_r=float(getattr(settings, "exitJudgeProfitFloorR", 0.25)),
            loss_floor_r=float(getattr(settings, "exitJudgeLossFloorR", -0.5)),
            hold_threshold=float(getattr(settings, "exitJudgeHoldThreshold", 0.65)),
            close_threshold=float(getattr(settings, "exitJudgeCloseThreshold", 0.65)),
        )

    async def _managed_positions(
        self, broker_by_ticket: dict[str, PositionData]
    ) -> list[PositionData]:
        open_tickets = {str(leg.get("ticket")) for leg in await self._store.list_open()}
        return [pos for ticket, pos in broker_by_ticket.items() if ticket in open_tickets]

    async def _adopt_new_fills(
        self,
        broker_by_ticket: dict[str, PositionData],
        prices: Mapping[str, tuple[float, float]],
        *,
        now_ms: int,
    ) -> list[str]:
        open_tickets = {str(leg.get("ticket")) for leg in await self._store.list_open()}
        adopted: list[str] = []
        for ticket, position in broker_by_ticket.items():
            if ticket in open_tickets:
                continue
            reason = f"externally-opened: ticket {ticket} in MT5 with no open leg"
            current = self._current_price(position, prices)
            seed = current if current is not None else position.price_open
            await self._store.record_open(
                ticket,
                symbol=position.symbol,
                direction=position.side,
                lots=position.volume,
                entry=position.price_open,
                sl=position.sl,
                tp=position.tp,
                opened_at_ms=position.time_ms,
                session=session_for_timestamp(position.time_ms),
                externally_opened=True,
                actor="loop",
                reason=reason,
                excursion=seed,
            )
            self._excursion[ticket] = seed
            await self._store.append_event(
                ticket,
                timestamp_ms=now_ms,
                kind="reconcile",
                actor="loop",
                price=seed,
                reason=f"reconcile: adopted externally-opened ticket {ticket} "
                "with excursion seeded at first sight",
            )
            logger.warning(reason, extra=log_extra(ticket=ticket, symbol=position.symbol))
            adopted.append(ticket)
        return adopted

    async def _resolve_missing(
        self, ticket: str, leg: Mapping[str, Any], *, now_ms: int
    ) -> Literal["deal", "unknown", "retry"]:
        """Resolve one leg the broker no longer reports (never deletes it).

        P&L semantics (review §2.9): deal-matched closes record
        ``pnl=deal.profit`` only, while flatten closes use
        ``profit + swap``. The asymmetry is deliberate, not an oversight:
        :class:`~app.broker.base.DealData` carries no swap field (MT5
        history-deal records expose profit per deal; swap lives on the
        position, which is already gone on this path), and the leg document
        carries no reliable position-level swap snapshot either — so there
        is no swap value to add without inventing data. Profit-only it is.
        """
        raw_opened = leg.get("openedAt", now_ms)
        opened_at_ms = raw_opened if isinstance(raw_opened, int) else now_ms
        start_ms = max(opened_at_ms, now_ms - self._config.deals_lookback_ms)
        try:
            deals = await self._broker.deals_by_time(start_ms, now_ms)
        except BrokerError as exc:
            logger.warning(
                "Deals history unreadable; missing ticket stays open for retry",
                extra=log_extra(ticket=ticket, error=str(exc)),
            )
            return "retry"
        matches = [
            deal for deal in deals if str(deal.position_id) == ticket or str(deal.ticket) == ticket
        ]
        if matches:
            deal = max(matches, key=lambda candidate: candidate.time_ms)
            pnl = float(deal.profit)
            reason = f"broker-close: matched deal {deal.ticket} @ {deal.price}"
            entry = _number(leg.get("entry"))
            closed_at_ms = int(deal.time_ms)
            mfe, mae = await self._excursions(
                symbol=str(leg.get("symbol", "")),
                ticket=ticket,
                entry=entry,
                lots=_number(leg.get("lots")),
                direction=_direction(leg),
                from_ms=opened_at_ms,
                to_ms=closed_at_ms,
            )
            r_multiple = self._r_multiple(
                entry=entry, sl=_entry_sl(leg), lots=_number(leg.get("lots")), pnl=pnl
            )
            await self._store.record_close(
                ticket,
                exit_price=float(deal.price),
                closed_at_ms=closed_at_ms,
                pnl=pnl,
                outcome=_outcome(pnl),
                close_reason="broker-close",
                r_multiple=r_multiple,
                mfe=mfe,
                mae=mae,
                actor="broker",
                reason=reason,
                price=float(deal.price),
            )
            await self._link_decision(
                leg,
                ticket=ticket,
                outcome=_outcome(pnl),
                r_multiple=r_multiple,
                mfe=mfe,
                mae=mae,
                close_reason="broker-close",
            )
            if self._cooldown is not None and (leg is None or leg.get("method") != ST_METHOD):
                self._cooldown.record_close(_direction(leg), closed_at_ms, pnl)
            self._excursion.pop(ticket, None)
            self._flatten_retry_at.pop(ticket, None)
            self._time_stop_fallback_warned.discard(ticket)
            self._time_stop_extended.discard(ticket)
            logger.info(reason, extra=log_extra(ticket=ticket))
            return "deal"
        entry_raw = leg.get("entry", 0.0)
        entry = float(entry_raw) if isinstance(entry_raw, (int, float)) else 0.0
        reason = f"unknown-exit: ticket {ticket} absent in MT5 with no matching deal"
        # Reconcile note first: record_close resolves the leg, after which no
        # further event can be appended to it.
        await self._store.append_event(
            ticket,
            timestamp_ms=now_ms,
            kind="reconcile",
            actor="broker",
            price=entry,
            reason=f"reconcile: {reason}",
        )
        # The exit is unknown, so pnl is genuinely 0.0 (rMultiple 0.0); the
        # excursions still describe the observed entry→now window.
        mfe, mae = await self._excursions(
            symbol=str(leg.get("symbol", "")),
            ticket=ticket,
            entry=entry,
            lots=_number(leg.get("lots")),
            direction=_direction(leg),
            from_ms=opened_at_ms,
            to_ms=now_ms,
        )
        await self._store.record_close(
            ticket,
            exit_price=entry,
            closed_at_ms=now_ms,
            pnl=0.0,
            outcome="breakeven",
            close_reason="unknown-exit",
            r_multiple=0.0,
            mfe=mfe,
            mae=mae,
            actor="broker",
            reason=reason,
            price=entry,
        )
        await self._link_decision(
            leg,
            ticket=ticket,
            outcome="breakeven",
            r_multiple=0.0,
            mfe=mfe,
            mae=mae,
            close_reason="unknown-exit",
        )
        self._excursion.pop(ticket, None)
        self._flatten_retry_at.pop(ticket, None)
        self._time_stop_fallback_warned.discard(ticket)
        self._time_stop_extended.discard(ticket)
        logger.warning(reason, extra=log_extra(ticket=ticket))
        return "unknown"

    async def _flatten(
        self,
        managed: list[PositionData],
        prices: Mapping[str, tuple[float, float]],
        *,
        now_ms: int,
        actor: LifecycleActor,
        close_reason: str,
        legs: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> list[str]:
        closed: list[str] = []
        weekend = actor == "weekend"
        for position in managed:
            ticket = str(position.ticket)
            # One note per backoff window, not one per 5s poll. A failed close
            # is expected while the broker is between its last Friday bar and
            # the weekend reopen; retrying 176 times spams the lifecycle.
            # Kill-switch/time-stop flattens keep the old immediate retry.
            if weekend and now_ms < self._flatten_retry_at.get(ticket, 0):
                continue
            leg = (legs or {}).get(ticket)
            current = self._current_price(position, prices)
            exit_price = current if current is not None else position.price_open
            pnl = float(position.profit) + float(position.swap)
            reason = f"{close_reason}: market-close ticket {ticket} @ {exit_price}"
            try:
                done = await self._broker.close_position(position.ticket)
            except BrokerError as exc:
                if weekend:
                    self._flatten_retry_at[ticket] = now_ms + self._config.flatten_retry_backoff_ms
                logger.warning(
                    "Flatten close failed; position stays managed for retry",
                    extra=log_extra(ticket=ticket, error=str(exc)),
                )
                await self._store.append_event(
                    ticket,
                    timestamp_ms=now_ms,
                    kind="note",
                    actor=actor,
                    price=exit_price,
                    reason=f"{close_reason} close failed: {exc}",
                )
                continue
            if not done:
                self._flatten_retry_at.pop(ticket, None)
                self._time_stop_fallback_warned.discard(ticket)
                self._time_stop_extended.discard(ticket)
                logger.warning(
                    "Flatten raced a broker close; next cycle resolves it",
                    extra=log_extra(ticket=ticket),
                )
                continue
            self._flatten_retry_at.pop(ticket, None)
            mfe, mae = await self._excursions(
                symbol=position.symbol,
                ticket=ticket,
                entry=position.price_open,
                lots=position.volume,
                direction=position.side,
                from_ms=position.time_ms,
                to_ms=now_ms,
            )
            r_multiple = self._r_multiple(
                entry=position.price_open,
                sl=(_entry_sl(leg) if leg is not None else position.sl),
                lots=position.volume,
                pnl=pnl,
            )
            await self._store.record_close(
                ticket,
                exit_price=exit_price,
                closed_at_ms=now_ms,
                pnl=pnl,
                outcome=_outcome(pnl),
                close_reason=close_reason,
                r_multiple=r_multiple,
                mfe=mfe,
                mae=mae,
                actor=actor,
                reason=reason,
                price=exit_price,
            )
            await self._link_decision(
                leg,
                ticket=ticket,
                outcome=_outcome(pnl),
                r_multiple=r_multiple,
                mfe=mfe,
                mae=mae,
                close_reason=close_reason,
            )
            if self._cooldown is not None and (leg is None or leg.get("method") != ST_METHOD):
                self._cooldown.record_close(position.side, now_ms, pnl)
            self._excursion.pop(ticket, None)
            self._time_stop_fallback_warned.discard(ticket)
            self._time_stop_extended.discard(ticket)
            logger.info(reason, extra=log_extra(ticket=ticket))
            closed.append(ticket)
        return closed

    async def _link_decision(
        self,
        leg: Mapping[str, Any] | None,
        *,
        ticket: str,
        outcome: str,
        r_multiple: float,
        mfe: float,
        mae: float,
        close_reason: str,
    ) -> None:
        """Attach the close outcome to the setup's decision row; fail-open."""
        decision = self._last_exit_decision.pop(ticket, None)
        self._last_judged_bars.pop(ticket, None)
        self._last_judged_action.pop(ticket, None)
        if self._decision_log is None or leg is None:
            return
        setup_id = leg.get("setupId")
        if not isinstance(setup_id, str) or not setup_id:
            return
        try:
            await self._decision_log.link_outcome(
                setup_id,
                trade_id=ticket,
                outcome=outcome,
                r_multiple=r_multiple,
                mfe=mfe,
                mae=mae,
                close_reason=close_reason,
                time_stop_bars=(
                    self._config.time_stop_bars if close_reason == "time-stop" else None
                ),
                time_stop_r=r_multiple if close_reason == "time-stop" else None,
                jev_hold_probability=(decision.hold_probability if decision is not None else None),
            )
        except Exception:
            logger.warning(
                "Decision outcome link failed; continuing",
                extra=log_extra(ticket=ticket, setup_id=setup_id),
                exc_info=True,
            )

    def _tp_give_back(
        self,
        position: PositionData,
        leg: Mapping[str, Any],
        prices: Mapping[str, tuple[float, float]],
    ) -> bool:
        """True when a near-target position has given back enough to close.

        Arms only once the best print is within ``tp_giveback_arm_r`` of the
        take profit, so a trade that is not about to finish is never touched.
        It closes; it never moves a stop, so it cannot widen risk.

        TP is broker truth (``position.tp``) so a manual edit is honoured; the
        frozen leg is only a fallback. Risk is the fill-based entry-to-initial-
        stop distance (the same basis as ``_r_now`` and the exit judge), not the
        pre-fill proposal distance.
        """
        arm_r = self._config.tp_giveback_arm_r
        give_r = self._config.tp_giveback_r
        if arm_r is None or give_r is None:
            return False
        # ST legs exit only at TP / SL / the strategy's own time exit.
        if leg.get("method") == ST_METHOD:
            return False
        ticket = str(position.ticket)
        best = self._excursion.get(ticket)
        if best is None:
            return False
        current = self._current_price(position, prices)
        if current is None:
            return False
        raw_entry = leg.get("entry", position.price_open)
        entry = float(raw_entry) if isinstance(raw_entry, (int, float)) else position.price_open
        entry_sl = _entry_sl(leg)
        risk = abs(entry - entry_sl) if entry_sl is not None else _sl_distance(leg)
        if risk is None or risk <= 0.0:
            return False
        raw_tp = position.tp if position.tp > 0.0 else leg.get("tp")
        if not isinstance(raw_tp, (int, float)):
            return False
        tp = float(raw_tp)
        long = _direction(leg) == "long"
        remaining_r = (tp - best) / risk if long else (best - tp) / risk
        retrace_r = (best - current) / risk if long else (current - best) / risk
        if remaining_r <= 0.5:
            logger.debug(
                "TP give-back near arm",
                extra=log_extra(
                    ticket=ticket,
                    remaining_r=remaining_r,
                    retrace_r=retrace_r,
                    arm_r=arm_r,
                    give_r=give_r,
                ),
            )
        if remaining_r > arm_r:
            return False
        if retrace_r < give_r:
            return False
        logger.info(
            "TP give-back exit",
            extra=log_extra(ticket=ticket, remaining_r=remaining_r, retrace_r=retrace_r),
        )
        return True

    async def _trail_one(
        self,
        position: PositionData,
        leg: Mapping[str, Any],
        prices: Mapping[str, tuple[float, float]],
        *,
        now_ms: int,
    ) -> Literal["modified", "held", "widening", "failure"]:
        # ST legs exit only at TP / SL / the strategy's own time exit, and must
        # never have their stop edited mid-trade (ST plan §6.3).
        if leg.get("method") == ST_METHOD:
            return "held"
        ticket = str(position.ticket)
        current = self._current_price(position, prices)
        if current is None:
            logger.debug("No price for trailing; holding", extra=log_extra(ticket=ticket))
            return "held"
        raw_direction = leg.get("direction")
        if raw_direction == "long":
            direction: TradeDirection = "long"
        elif raw_direction == "short":
            direction = "short"
        else:
            logger.warning("Unknown direction; holding", extra=log_extra(ticket=ticket))
            return "held"
        raw_entry = leg.get("entry", position.price_open)
        entry = float(raw_entry) if isinstance(raw_entry, (int, float)) else position.price_open
        if ticket in self._excursion:
            previous = self._excursion[ticket]
        else:
            # Resumed leg (review §2.8): reseed from the persisted high-water
            # mark when present instead of restarting from the entry price,
            # which would understate MFE until price re-exceeds the mark.
            stored = leg.get("excursion")
            previous = float(stored) if isinstance(stored, (int, float)) else entry
        excursion = max(previous, current) if direction == "long" else min(previous, current)
        self._excursion[ticket] = excursion
        await self._persist_excursion(ticket, excursion)

        entry_atr = _entry_atr(leg)
        if entry_atr is None:
            logger.debug("No entry ATR; trailing skipped", extra=log_extra(ticket=ticket))
            return "held"
        intended = compute_trailing_stop(
            entry=entry,
            current=current,
            direction=direction,
            entry_atr=entry_atr,
            excursion=excursion,
            enabled=self._config.trailing_enabled,
            atr_trail_multiplier=self._config.atr_trail_multiplier,
            break_even_buffer_points=self._config.break_even_buffer_points,
            point=self._config.point,
            sl_distance=_sl_distance(leg),
            current_sl=position.sl,
        )
        if intended is None or intended == position.sl:
            logger.debug("Trailing holds", extra=log_extra(ticket=ticket))
            return "held"
        if direction == "long" and intended < position.sl:
            logger.warning(
                "Widening SL rejected",
                extra=log_extra(ticket=ticket, intended_sl=intended, current_sl=position.sl),
            )
            return "widening"
        if direction == "short" and intended > position.sl:
            logger.warning(
                "Widening SL rejected",
                extra=log_extra(ticket=ticket, intended_sl=intended, current_sl=position.sl),
            )
            return "widening"
        if direction == "long":
            modify_reason = "break-even" if position.sl < entry <= intended else "trailing"
        else:
            modify_reason = "break-even" if position.sl > entry >= intended else "trailing"
        try:
            applied = await self._broker.modify_position(position.ticket, intended, position.tp)
        except BrokerError as exc:
            logger.warning(
                "Trailing modify rejected",
                extra=log_extra(ticket=ticket, intended_sl=intended, error=str(exc)),
            )
            await self._store.append_event(
                ticket,
                timestamp_ms=now_ms,
                kind="note",
                actor="loop",
                price=current,
                reason=f"modify-rejected: intended SL {intended}: {exc}",
                sl=position.sl,
                tp=position.tp,
            )
            return "failure"
        if not applied:
            logger.warning(
                "Modify raced a broker close; next cycle resolves it",
                extra=log_extra(ticket=ticket, intended_sl=intended),
            )
            return "failure"
        await self._store.record_modify(
            ticket,
            sl=intended,
            tp=position.tp,
            timestamp_ms=now_ms,
            actor="loop",
            reason=modify_reason,
            price=current,
        )
        logger.info(
            "Trailing modify applied",
            extra=log_extra(
                ticket=ticket, intended_sl=intended, applied_sl=intended, reason=modify_reason
            ),
        )
        return "modified"

    def _current_price(
        self, position: PositionData, prices: Mapping[str, tuple[float, float]]
    ) -> float | None:
        """Return the exit-side price for ``position`` (longs at bid, shorts at ask)."""
        quote = prices.get(position.symbol)
        if quote is None:
            return None
        bid, ask = quote
        return bid if position.side == "long" else ask

    async def _excursions(
        self,
        *,
        symbol: str,
        ticket: str,
        entry: float,
        lots: float,
        direction: TradeDirection,
        from_ms: int,
        to_ms: int,
    ) -> tuple[float, float]:
        """Return ``(mfe, mae)`` in USD over bars overlapping ``[entry, exit]``.

        The window is the M15 bars whose span ``[open, open + M15)`` overlaps
        the live entry→exit span, ``from_ms`` floored to its M15 boundary; a
        trade exiting exactly on a boundary does not count the next bar. The
        backtest (``backtest/runner.py``) starts one M15 bar earlier — at its
        signal bar's OPEN — so for the same geometry live MAE/MFE sit slightly
        lower. For a long ``mfe = max(highs) − entry`` and
        ``mae = entry − min(lows)``, short mirrored, times
        ``notional = lots * contract_size``. Without a bar reader, a failed
        read, an inverted window, or an unresolvable contract size the pair is
        ``(0.0, 0.0)`` — the close path never raises.
        """
        if self._bars_fn is None or self._contract_size is None:
            return 0.0, 0.0
        if to_ms < from_ms:
            return 0.0, 0.0
        start_ms = (from_ms // M15_MS) * M15_MS
        try:
            bars = await self._bars_fn(symbol, start_ms, to_ms)
        except Exception:
            logger.warning(
                "MAE/MFE bar read failed; recording 0.0",
                extra=log_extra(ticket=ticket),
            )
            return 0.0, 0.0
        last_ms = max(to_ms - 1, from_ms)
        bars = [
            bar for bar in bars if bar.time * 1000 + M15_MS > from_ms and bar.time * 1000 <= last_ms
        ]
        if not bars:
            return 0.0, 0.0
        notional = lots * self._contract_size
        if notional <= 0:
            return 0.0, 0.0
        highs = max(bar.high for bar in bars)
        lows = min(bar.low for bar in bars)
        if direction == "long":
            mfe, mae = max(0.0, highs - entry), max(0.0, entry - lows)
        else:
            mfe, mae = max(0.0, entry - lows), max(0.0, highs - entry)
        return mfe * notional, mae * notional

    def _r_multiple(self, *, entry: float, sl: float | None, lots: float, pnl: float) -> float:
        """Return ``pnl / risk_usd``; ``0.0`` when risk is unknowable.

        ``sl`` is the entry-time stop (see :func:`_entry_sl`) — never the
        BE/trailed working stop — so ``risk_usd = lots * |entry − sl| *
        contract_size`` matches the backtest's ``open_pos.sl_dist`` basis.
        A missing/``None`` SL, a zero SL, or a non-positive risk keeps the
        stored default of ``0.0``; it never raises.
        """
        if self._contract_size is None or sl is None:
            return 0.0
        risk_usd = lots * abs(entry - sl) * self._contract_size
        if risk_usd <= 0:
            return 0.0
        return pnl / risk_usd

    async def _persist_excursion(self, ticket: str, excursion: float) -> None:
        """Write the high-water mark through without disturbing the cycle.

        Duck-typed (review §2.8): older stores without ``save_excursion``
        keep working — the mark simply stays memory-only for them.
        Failures log at debug and never break the trail cycle.
        """
        saver = getattr(self._store, "save_excursion", None)
        if not callable(saver):
            return
        try:
            await saver(ticket, excursion)
        except Exception:
            logger.debug("Excursion persist skipped", extra=log_extra(ticket=ticket))


__all__ = [
    "BarsReader",
    "CycleResult",
    "InMemoryTradeStore",
    "LifecycleActor",
    "LifecycleConfig",
    "LifecycleKind",
    "LifecycleManager",
    "TradeDirection",
    "TradeOutcome",
    "TradeStore",
]
