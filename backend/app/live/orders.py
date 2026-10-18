"""Pre-trade revalidation + ``order_send`` wrapper (Phase 5 plan §5.2).

A ``trade`` verdict from the pipeline runner carries a fully-sized proposal,
but the market moved during the 30–90s pipeline run — so the loop re-checks
the proposal instead of blindly executing it:

1. **Fresh-gate revalidation** — :func:`revalidate` re-runs the Phase 3 engine
   (:func:`app.risk.engine.evaluate`, called, never modified) against a fresh
   account snapshot + current price. Daily-loss, drawdown, open-risk, session,
   and calendar gates can all have tripped mid-run; any trip is a ``gate-veto``
   outcome and nothing is sent.
2. **Price-staleness check** — the *adverse* move (long: current above entry;
   short: current below entry) is measured in points. Favorable moves are
   allowed; only an adverse move above ``max_entry_slippage_points`` is a
   logged ``entry-stale`` skip, never a chase.
3. **Idempotent send** — every send carries the setup id as the order comment
   (:func:`build_order_comment`, built before the first send so crash recovery
   can match intent to fills). After an ambiguous failure (a retryable IPC
   fault with unknown broker state) the wrapper reconciles
   :meth:`BrokerClient.positions` against the pre-send ticket set before
   retrying, so a fill-that-looked-like-a-timeout is adopted, never doubled.
4. **Retry taxonomy** — ``OrderRejected`` is recorded with retcode/comment and
   never retried; retryable :class:`~app.broker.base.BrokerError` faults
   (``TransientIpcError``, ``BrokerUnavailable``) retry bounded with
   exponential backoff, then become a recorded ``failed`` outcome; any other
   broker fault fails fast with no retry.

Every outcome is an :class:`OrderOutcome` linking setup id → pipeline run id
→ ticket-or-reason, and is handed to the optional audit sink (every outcome)
plus the optional open-leg writer (fills only, via the same ``record_open``
shape :class:`app.live.repository.TradeLifecycleRepository` provides, so the
repository plugs in unchanged).

Pure except :func:`place_order` (one broker client + optional writers). Tests
drive this module with ``FakeBroker`` / scripted subclasses only — no live
MT5, no network, no keys.

Fill-price estimates (Phase 5 review §2.7): ``order_send_market`` returns
only a ticket, never a fill price, so every fill persisted from the normal
send path records ``entry=current_price`` — the pre-send quote, an
*estimate*, not broker truth. Such outcomes carry
``OrderOutcome.fill_estimated=True``. Only the ambiguous-reconcile path
persists broker truth (``adopted.price_open``, ``fill_estimated=False``).
Later spread/slippage analysis MUST NOT treat ``fill_estimated`` legs as
broker truth: compare them against the broker's deal/position price (or
exclude them) instead of assuming the persisted entry is exact.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from app.broker.base import (
    BrokerClient,
    BrokerError,
    OrderRejected,
    PositionData,
    SymbolSpec,
)
from app.logging_setup import log_extra
from app.risk.engine import TradeIdea, evaluate
from app.risk.session import BlockedWindow, session_for_timestamp
from app.risk.types import SizingResult

logger = logging.getLogger(__name__)

OrderStatus = Literal["filled", "gate-veto", "entry-stale", "rejected", "failed"]
OrderSide = Literal["long", "short"]

#: Contract ``TradingSession`` values accepted verbatim as a proposal session
#: (mirrors ``app.risk.session.TradingSession``).
ORDER_SESSIONS = ("asian", "london", "newyork", "rollover")

#: Lifecycle actors accepted by the open-leg writer (mirrors
#: ``app.live.repository.LifecycleActor``); keeps ``OpenLegWriter`` structurally
#: compatible with ``TradeLifecycleRepository``.
OrderActor = Literal["loop", "broker", "operator", "weekend", "kill-switch"]

#: MT5 order comments are capped at 31 characters.
MAX_ORDER_COMMENT_LEN = 31

#: Default staleness budget in points (adverse price distance ÷ ``spec.point``).
#: 20 points = $0.20 on gold, ~2x the modeled 0.10/side slippage. The old 50
#: allowed a 5x adverse fill and rejected favorable moves.
DEFAULT_MAX_ENTRY_SLIPPAGE_POINTS = 20.0

#: Default bounded-retry budget for retryable IPC faults (retries after the first send).
DEFAULT_MAX_RETRIES = 2

#: Default base backoff between retries (doubled per attempt).
DEFAULT_RETRY_BACKOFF_S = 1.0


@dataclass(frozen=True, slots=True)
class OrderProposal:
    """The pipeline's sized trade verdict, ready for revalidation."""

    symbol: str
    direction: OrderSide
    entry: float
    sl: float
    tp: float
    lots: float
    setup_id: str
    run_id: str
    session: str = "live"
    #: Strategy method that produced the proposal (P2-1). Threaded onto the
    #: open leg so every trade is attributable to its method; ``None`` when
    #: the caller does not tag one.
    method: str | None = None
    #: Entry ATR at trigger (review F3). Persisted on the open leg as
    #: ``riskInputs.atr`` so live ATR trailing/break-even has the entry volatility
    #: it needs — without it ``_trail_one`` skips (``trailingStopEnabled`` was a
    #: no-op live). ``None`` when unknown (then trailing stays skipped, as today).
    atr: float | None = None
    #: Entry SL distance in price units (review F3/F4); persisted alongside the
    #: ATR for the trailing/BE math. ``None`` when unknown.
    sl_distance: float | None = None


@dataclass(frozen=True, slots=True)
class GateSnapshot:
    """Fresh account/risk inputs for revalidation (mirrors the engine's call shape)."""

    equity: float
    spec: SymbolSpec
    now: datetime
    config: Any = None
    positions: Sequence[PositionData] = ()
    specs: Mapping[str, SymbolSpec] | None = None
    paused: bool = False
    day_baseline: float | None = None
    peak_equity: float | None = None
    blocked_windows: tuple[BlockedWindow, ...] = ()
    kelly_pct: float | None = None
    drawdown_cooldown_until: datetime | None = None


@dataclass(frozen=True, slots=True)
class OrderOutcome:
    """One placed-or-skipped order: setup id → run id → ticket-or-reason.

    ``fill_estimated`` is True when a ``filled`` outcome persisted the
    pre-send quote as the entry (normal send path — see the module
    docstring); False covers broker-truth fills (ambiguous-reconcile path,
    which adopts ``price_open``) and all non-fill outcomes.
    """

    status: OrderStatus
    setup_id: str
    run_id: str
    ticket: int | None
    reason: str | None
    gate: str | None
    attempts: int
    comment: str
    reconciled: bool = False
    fill_estimated: bool = False


class OpenLegWriter(Protocol):
    """The ``record_open`` shape fills persist through (repository-compatible)."""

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
        actor: OrderActor = "loop",
        reason: str | None = None,
        method: str | None = None,
    ) -> str:
        """Insert the open leg for ``ticket`` and return the inserted id."""
        ...


class OrderAuditSink(Protocol):
    """Every final outcome is handed here (in-memory in tests, decision rows later)."""

    def record(self, outcome: OrderOutcome) -> None:
        """Record one final :class:`OrderOutcome`."""
        ...


class InMemoryOrderAudit:
    """Test/dry-run audit sink: appends every outcome to :attr:`outcomes`."""

    def __init__(self) -> None:
        self.outcomes: list[OrderOutcome] = []

    def record(self, outcome: OrderOutcome) -> None:
        """Append ``outcome`` to the in-memory list."""
        self.outcomes.append(outcome)


def build_order_comment(setup_id: str) -> str:
    """Return the idempotency comment for ``setup_id`` (always contains it).

    MT5 caps comments at 31 characters, so the slug is sanitised and
    truncated — the setup id's tail is the most distinctive part, so the
    prefix is dropped first when over budget.
    """
    slug = re.sub(r"[^A-Za-z0-9._-]", "-", setup_id.strip()) or "setup"
    comment = f"live-{slug}"
    if len(comment) <= MAX_ORDER_COMMENT_LEN:
        return comment
    return comment[-MAX_ORDER_COMMENT_LEN:]


def entry_drift_points(entry: float, current: float, point: float) -> float:
    """Return absolute distance in points (diagnostics only; not the entry gate).

    The entry gate is :func:`adverse_drift_points`; this absolute helper is
    kept for reporting/tests and must not be used to accept or reject a fill.
    """
    if point <= 0:
        return abs(current - entry)
    return abs(current - entry) / point


def adverse_drift_points(entry: float, current: float, point: float, direction: OrderSide) -> float:
    """Return the *adverse* move in points; favorable moves return 0.

    A long is hurt when the current price is above the proposal entry (buying
    higher); a short is hurt when it is below (selling lower). This is the
    entry-staleness budget, so a favorable move must never be rejected.
    """
    adverse = current - entry if direction == "long" else entry - current
    if adverse <= 0:
        return 0.0
    return adverse if point <= 0 else adverse / point


def revalidate(proposal: OrderProposal, gates: GateSnapshot, *, price: float) -> SizingResult:
    """Re-run the Phase 3 engine against the fresh snapshot (pure, no IO).

    The stop distance comes from the proposal (``|entry − sl|``); ``price`` is
    the *current* price, so the max-notional gate prices the fill the broker
    would actually give. A non-``None`` ``veto`` means the order must not send.
    """
    idea = TradeIdea(
        sl_distance=abs(proposal.entry - proposal.sl),
        price=price,
        direction=proposal.direction,
    )
    return evaluate(
        idea,
        equity=gates.equity,
        config=gates.config,
        spec=gates.spec,
        now=gates.now,
        day_baseline=gates.day_baseline,
        peak_equity=gates.peak_equity,
        positions=gates.positions,
        specs=gates.specs,
        paused=gates.paused,
        blocked_windows=gates.blocked_windows,
        kelly_pct=gates.kelly_pct,
        drawdown_cooldown_until=gates.drawdown_cooldown_until,
    )


def _now_ms() -> int:
    """Return wall-clock Unix milliseconds (fill timestamp source)."""
    return int(time.time() * 1000)


async def _new_fill_since(
    broker: BrokerClient, tickets_before: frozenset[int], symbol: str
) -> PositionData | None:
    """Return a position opened since the snapshot, or None.

    Never raises: a reconcile read that itself fails just means "unknown",
    and the caller retries the send on its normal backoff. The failure is
    logged at warning level so a journal review can tell "reconcile
    unreadable" apart from "no fill found" (P0-5).
    """
    try:
        current = await broker.positions()
    except BrokerError as exc:
        logger.warning(
            "Ambiguous-send reconcile read failed; treating as no fill",
            extra=log_extra(symbol=symbol, error=str(exc)),
        )
        return None
    for position in current:
        if position.ticket not in tickets_before and position.symbol == symbol:
            return position
    return None


def _session_for(proposal: OrderProposal, opened_at_ms: int) -> str:
    """Return a valid ``TradingSession`` for the open leg.

    ``OrderProposal.session`` defaults to the literal ``"live"``, which is not
    a contract session. Keep it when it already names one; otherwise derive
    the honest session from the placement timestamp (P0-2).
    """
    if proposal.session in ORDER_SESSIONS:
        return proposal.session
    return session_for_timestamp(opened_at_ms)


async def _record_fill(
    trades: OpenLegWriter | None,
    *,
    ticket: int,
    proposal: OrderProposal,
    lots: float,
    fill_price: float,
    opened_at_ms: int,
) -> None:
    """Persist the open leg through ``trades`` when one is wired in."""
    if trades is None:
        return
    risk_inputs: dict[str, Any] | None = None
    if proposal.atr is not None or proposal.sl_distance is not None:
        # Review F3: freeze the entry ATR + SL distance so live trailing/BE can
        # resolve 1R (``_entry_atr``/``_sl_distance`` read these keys) — without
        # it ``_trail_one`` skips and ``trailingStopEnabled`` is a silent no-op.
        risk_inputs = {}
        if proposal.atr is not None:
            risk_inputs["atr"] = proposal.atr
        if proposal.sl_distance is not None:
            risk_inputs["slDistance"] = proposal.sl_distance
    await trades.record_open(
        str(ticket),
        symbol=proposal.symbol,
        direction=proposal.direction,
        lots=lots,
        entry=fill_price,
        sl=proposal.sl,
        tp=proposal.tp,
        opened_at_ms=opened_at_ms,
        session=_session_for(proposal, opened_at_ms),
        setup_id=proposal.setup_id,
        agent_run_id=proposal.run_id,
        risk_inputs=risk_inputs,
        method=proposal.method,
    )


async def place_order(
    proposal: OrderProposal,
    *,
    broker: BrokerClient,
    current_price: float,
    gates: GateSnapshot,
    max_entry_slippage_points: float = DEFAULT_MAX_ENTRY_SLIPPAGE_POINTS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    trades: OpenLegWriter | None = None,
    audit: OrderAuditSink | None = None,
    opened_at_ms: int | None = None,
    on_drawdown_trip: Callable[[], Awaitable[None]] | None = None,
) -> OrderOutcome:
    """Revalidate ``proposal`` and send it, returning the linked outcome.

    Never raises :class:`~app.broker.base.BrokerError` — every broker fault
    maps to a ``rejected``/``failed`` outcome. Unexpected (non-broker)
    exceptions propagate: they are bugs, not market outcomes.

    Fill-price note (Phase 5 review §2.7): a normal-path ``filled`` outcome
    persists ``entry=current_price`` (the pre-send quote) because
    ``order_send_market`` returns only a ticket — the stored leg is an
    estimate (``fill_estimated=True``). Only the ambiguous-reconcile path
    persists broker truth (the adopted position's ``price_open``,
    ``fill_estimated=False``). Spread/slippage analysis must treat
    ``fill_estimated`` legs accordingly (see the module docstring).
    """
    if max_entry_slippage_points < 0:
        raise ValueError(f"max_entry_slippage_points must be >= 0, got {max_entry_slippage_points}")
    if max_retries < 0:
        raise ValueError(f"max_retries must be >= 0, got {max_retries}")
    if retry_backoff_s < 0:
        raise ValueError(f"retry_backoff_s must be >= 0, got {retry_backoff_s}")
    if proposal.lots <= 0:
        outcome = OrderOutcome(
            status="failed",
            setup_id=proposal.setup_id,
            run_id=proposal.run_id,
            ticket=None,
            reason="invalid-lots",
            gate=None,
            attempts=0,
            comment=build_order_comment(proposal.setup_id),
        )
        if audit is not None:
            audit.record(outcome)
        return outcome

    comment = build_order_comment(proposal.setup_id)
    stamp_ms = opened_at_ms if opened_at_ms is not None else _now_ms()

    def _finish(outcome: OrderOutcome) -> OrderOutcome:
        if audit is not None:
            audit.record(outcome)
        return outcome

    # A zero/negative/NaN quote is corrupt, not a favorable move: never send it.
    if not (current_price > 0):
        logger.warning(
            "Invalid current price; skipping entry",
            extra=log_extra(symbol=proposal.symbol, price=current_price),
        )
        return _finish(
            OrderOutcome(
                status="entry-stale",
                setup_id=proposal.setup_id,
                run_id=proposal.run_id,
                ticket=None,
                reason="invalid-price",
                gate=None,
                attempts=0,
                comment=comment,
            )
        )

    # Step 1 — fresh-gate revalidation against the current snapshot + price.
    sizing = revalidate(proposal, gates, price=current_price)
    if sizing.veto is not None:
        logger.warning(
            "Pre-trade revalidation veto",
            extra=log_extra(symbol=proposal.symbol, gate=sizing.veto.gate),
        )
        # A FRESH drawdown trip (numeric observed; an active cooldown reports a
        # string) arms the persisted cooldown through the one runtime-state
        # source, so the next scan sees a cooldown rather than re-tripping.
        if (
            on_drawdown_trip is not None
            and sizing.veto.gate == "drawdown"
            and isinstance(sizing.veto.observed, (int, float))
        ):
            await on_drawdown_trip()
        return _finish(
            OrderOutcome(
                status="gate-veto",
                setup_id=proposal.setup_id,
                run_id=proposal.run_id,
                ticket=None,
                reason=f"risk-{sizing.veto.gate}",
                gate=sizing.veto.gate,
                attempts=0,
                comment=comment,
            )
        )

    # Step 2 — adverse-only staleness: a moved market is a skip, never a chase.
    drift = adverse_drift_points(
        proposal.entry, current_price, gates.spec.point, proposal.direction
    )
    # 1e-9 keeps an exactly-at-budget fill from being rejected by float noise.
    if drift > max_entry_slippage_points + 1e-9:
        logger.warning(
            "Stale entry skipped",
            extra=log_extra(
                symbol=proposal.symbol,
                direction=proposal.direction,
                drift_points=drift,
            ),
        )
        return _finish(
            OrderOutcome(
                status="entry-stale",
                setup_id=proposal.setup_id,
                run_id=proposal.run_id,
                ticket=None,
                reason="entry-stale",
                gate=None,
                attempts=0,
                comment=comment,
            )
        )

    # Never grow the order on revalidation: the fresh sizing can only confirm
    # or shrink the pipeline-sized lots when the snapshot moved mid-run.
    lots = proposal.lots
    if sizing.lots > 0:
        lots = min(proposal.lots, sizing.lots)

    # Step 3 — idempotent send. The comment (setup id) is fixed before the
    # first attempt and the pre-send ticket set lets ambiguous-timeout retries
    # adopt a fill-that-looked-like-a-failure instead of doubling it.
    try:
        before = await broker.positions()
        tickets_before = frozenset(position.ticket for position in before)
    except BrokerError:
        tickets_before = frozenset()

    attempts = 0
    while True:
        attempts += 1
        try:
            ticket = await broker.order_send_market(
                proposal.symbol,
                proposal.direction,
                lots,
                proposal.sl,
                proposal.tp,
                comment,
            )
        except OrderRejected as exc:
            logger.warning(
                "Order rejected",
                extra=log_extra(symbol=proposal.symbol, retcode=exc.retcode),
            )
            return _finish(
                OrderOutcome(
                    status="rejected",
                    setup_id=proposal.setup_id,
                    run_id=proposal.run_id,
                    ticket=None,
                    reason=f"rejected retcode={exc.retcode} {exc.comment}",
                    gate=None,
                    attempts=attempts,
                    comment=comment,
                )
            )
        except BrokerError as exc:
            if not exc.retryable or attempts > max_retries:
                logger.warning(
                    "Order send failed",
                    extra=log_extra(symbol=proposal.symbol, attempts=attempts),
                )
                return _finish(
                    OrderOutcome(
                        status="failed",
                        setup_id=proposal.setup_id,
                        run_id=proposal.run_id,
                        ticket=None,
                        reason=f"{type(exc).__name__}: {exc}",
                        gate=None,
                        attempts=attempts,
                        comment=comment,
                    )
                )
            # Ambiguous failure: the broker may have filled before the IPC
            # fault. Reconcile first — an adopted fill returns without resend.
            adopted = await _new_fill_since(broker, tickets_before, proposal.symbol)
            if adopted is not None:
                logger.warning(
                    "Ambiguous send reconciled to existing fill",
                    extra=log_extra(symbol=proposal.symbol, ticket=adopted.ticket),
                )
                await _record_fill(
                    trades,
                    ticket=adopted.ticket,
                    proposal=proposal,
                    lots=adopted.volume,
                    fill_price=adopted.price_open,
                    opened_at_ms=stamp_ms,
                )
                return _finish(
                    OrderOutcome(
                        status="filled",
                        setup_id=proposal.setup_id,
                        run_id=proposal.run_id,
                        ticket=adopted.ticket,
                        reason="reconciled-after-ambiguous-failure",
                        gate=None,
                        attempts=attempts,
                        comment=comment,
                        reconciled=True,
                        fill_estimated=False,
                    )
                )
            await sleep(retry_backoff_s * (2.0 ** (attempts - 1)))
            continue
        await _record_fill(
            trades,
            ticket=ticket,
            proposal=proposal,
            lots=lots,
            fill_price=current_price,
            opened_at_ms=stamp_ms,
        )
        logger.info(
            "Order filled",
            extra=log_extra(symbol=proposal.symbol, ticket=ticket),
        )
        return _finish(
            OrderOutcome(
                status="filled",
                setup_id=proposal.setup_id,
                run_id=proposal.run_id,
                ticket=ticket,
                reason=None,
                gate=None,
                attempts=attempts,
                comment=comment,
                fill_estimated=True,
            )
        )


__all__ = [
    "DEFAULT_MAX_ENTRY_SLIPPAGE_POINTS",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_RETRY_BACKOFF_S",
    "MAX_ORDER_COMMENT_LEN",
    "GateSnapshot",
    "InMemoryOrderAudit",
    "OpenLegWriter",
    "OrderAuditSink",
    "OrderOutcome",
    "OrderProposal",
    "OrderStatus",
    "adverse_drift_points",
    "build_order_comment",
    "entry_drift_points",
    "place_order",
    "revalidate",
]
