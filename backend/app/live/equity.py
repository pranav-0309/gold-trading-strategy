"""Tick-driven equity engine (Phase 5 plan §8).

Three layers:

1. **Live layer (in-memory, per-tick, zero broker calls).** :meth:`EquityEngine.on_tick`
   folds every tick into floating P&L over the managed positions::

       equity = lastBrokerBalance + Σ floating + Σ swap

   Floating is exit-side: longs mark at ``bid``, shorts at ``ask`` (standard
   MT5 semantics), scaled by ``volume * contract_size`` from the symbol
   registry. Cost per tick is microseconds; the MT5 worker thread is untouched.

2. **Persistence layer (throttled).** :meth:`EquityEngine.maybe_persist` writes
   ``equity_curve`` at most every ``persist_interval_s`` (default 5s) **plus**
   on every lifecycle event (``lifecycle_event=True``), so no trade edge is
   ever missing from the curve. Live docs carry ``provenance="live"``.

3. **Reconciliation layer (periodic broker truth).** :meth:`EquityEngine.reconcile`
   takes a real ``account_info`` + ``positions`` snapshot, corrects the
   baseline, feeds ``RuntimeStateService.observe_equity`` (peak + day-baseline
   gates — semantics unchanged, the engine only feeds them), persists a
   ``provenance="reconciled"`` doc, and tracks drift. Drift at or above
   ``drift_warn_pct`` sets the warning state the watchdog reads (plan §9).

Drawdown/daily-P&L semantics stay exactly the Phase 2/3 ones; this module
never computes gates, it only carries a caller-supplied ``drawdown_pct``
into persisted docs.
"""

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from app.broker.base import BrokerClient, PositionData, SymbolSpec
from app.broker.symbols import SymbolRegistry
from app.db.models import EquityPointDoc
from app.live.events import (
    AccountSnapshotThrottler,
    EventPublisher,
    build_account_snapshot_envelope,
)
from app.logging_setup import log_extra

logger = logging.getLogger(__name__)

Provenance = Literal["live", "reconciled"]


@dataclass(frozen=True, slots=True)
class ManagedPosition:
    """One position under lifecycle management (ticket-keyed, hedging aware)."""

    ticket: int
    symbol: str
    side: Literal["long", "short"]
    volume: float
    price_open: float
    swap: float = 0.0

    @classmethod
    def from_position(cls, position: PositionData) -> "ManagedPosition":
        """Build a managed position from a broker snapshot row."""
        return cls(
            ticket=position.ticket,
            symbol=position.symbol,
            side=position.side,
            volume=position.volume,
            price_open=position.price_open,
            swap=position.swap,
        )


@dataclass(frozen=True, slots=True)
class EquitySnapshot:
    """One in-memory equity fold (never persisted directly)."""

    timestamp_ms: int
    balance: float
    equity: float
    floating: float
    swap_total: float
    open_exposure: float


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    """Outcome of one broker-truth reconcile."""

    broker_balance: float
    broker_equity: float
    live_equity_before: float
    drift_pct: float
    warned: bool


class EquityCurveWriter(Protocol):
    """Persistence seam for ``equity_curve`` (Mongo writer in prod, memory in tests)."""

    async def append(self, doc: EquityPointDoc) -> None:
        """Persist one equity-curve document."""
        ...


class EquityObserver(Protocol):
    """The single ``RuntimeStateService`` method the engine feeds (exact signature)."""

    async def observe_equity(self, equity: float) -> None:
        """Fold a fresh equity sample into peak equity and the daily baseline."""
        ...


def floating_for(
    *,
    side: Literal["long", "short"],
    volume: float,
    price_open: float,
    bid: float,
    ask: float,
    contract_size: float,
) -> float:
    """Return floating P&L in account currency for one position at one tick.

    Longs exit at ``bid``, shorts at ``ask``; ``contract_size`` converts the
    price distance (``volume * contract_size`` ounces for gold).
    """
    if side == "long":
        return (bid - price_open) * volume * contract_size
    return (price_open - ask) * volume * contract_size


class EquityEngine:
    """In-memory tick fold + throttled persistence + broker-truth reconcile."""

    def __init__(
        self,
        registry: SymbolRegistry,
        *,
        persist_interval_s: float = 5.0,
        reconcile_interval_s: float = 60.0,
        drift_warn_pct: float = 1.0,
        broadcaster: EventPublisher | None = None,
        account_snapshot_throttle_ms: int = 2000,
        account_fields: Mapping[str, float] | None = None,
    ) -> None:
        if persist_interval_s <= 0:
            raise ValueError(f"persist_interval_s must be > 0, got {persist_interval_s}")
        if reconcile_interval_s <= 0:
            raise ValueError(f"reconcile_interval_s must be > 0, got {reconcile_interval_s}")
        if drift_warn_pct < 0:
            raise ValueError(f"drift_warn_pct must be >= 0, got {drift_warn_pct}")
        if account_snapshot_throttle_ms < 1:
            raise ValueError(
                f"account_snapshot_throttle_ms must be >= 1, got {account_snapshot_throttle_ms}"
            )
        self._registry = registry
        self._persist_interval_ms = int(persist_interval_s * 1000)
        self.reconcile_interval_s = reconcile_interval_s
        self._drift_warn_pct = drift_warn_pct
        self._broadcaster = broadcaster
        self._snapshot_throttle = AccountSnapshotThrottler(
            interval_ms=account_snapshot_throttle_ms
        )
        self._account_fields = dict(account_fields) if account_fields is not None else {}
        self._balance = 0.0
        self._positions: dict[int, ManagedPosition] = {}
        self._prices: dict[str, tuple[float, float]] = {}
        self._equity = 0.0
        self._floating = 0.0
        self._swap_total = 0.0
        self._open_exposure = 0.0
        self._last_tick_ms = 0
        self._last_persist_ms: int | None = None
        self._drift_pct: float | None = None
        self._drift_warn = False
        self._drift_count = 0

    @property
    def balance(self) -> float:
        """Last broker-reported balance (the fold baseline)."""
        return self._balance

    @property
    def equity(self) -> float:
        """Last folded (or reconciled) equity."""
        return self._equity

    @property
    def positions(self) -> list[ManagedPosition]:
        """Managed positions by ticket order (broker truth after reconcile)."""
        return [self._positions[ticket] for ticket in sorted(self._positions)]

    @property
    def drift_warn(self) -> bool:
        """True when the last reconcile drifted at/above the threshold."""
        return self._drift_warn

    @property
    def drift_pct(self) -> float | None:
        """Last reconcile drift in percent, or None before the first reconcile."""
        return self._drift_pct

    @property
    def drift_count(self) -> int:
        """Number of reconciles that tripped the drift threshold."""
        return self._drift_count

    def set_baseline(self, balance: float) -> None:
        """Set the balance baseline (startup / tests); equity resets to it."""
        self._balance = balance
        self._refold(self._last_tick_ms)

    def set_positions(self, positions: Iterable[ManagedPosition]) -> None:
        """Replace the managed set (lifecycle events); refolds immediately."""
        self._positions = {position.ticket: position for position in positions}
        self._refold(self._last_tick_ms)

    def on_tick(self, *, symbol: str, bid: float, ask: float, timestamp_ms: int) -> EquitySnapshot:
        """Fold one tick into equity. Pure CPU: no broker calls, no IO.

        The fold itself is never throttled; when a broadcaster is wired, the
        resulting ``account_snapshot`` publish is throttled at the WS fan-out
        (first fold publishes immediately, later folds at most every
        ``account_snapshot_throttle_ms`` of tick time). Emission never raises
        into the caller.
        """
        self._prices[symbol] = (bid, ask)
        self._last_tick_ms = timestamp_ms
        self._refold(timestamp_ms)
        self._emit_snapshot(timestamp_ms)
        return self.snapshot(timestamp_ms)

    def snapshot(self, timestamp_ms: int) -> EquitySnapshot:
        """Return the current fold stamped at ``timestamp_ms``."""
        return EquitySnapshot(
            timestamp_ms=timestamp_ms,
            balance=self._balance,
            equity=self._equity,
            floating=self._floating,
            swap_total=self._swap_total,
            open_exposure=self._open_exposure,
        )

    def _emit_snapshot(self, timestamp_ms: int) -> None:
        """Publish a throttled ``account_snapshot`` for the current fold, if wired."""
        broadcaster = self._broadcaster
        if broadcaster is None:
            return
        if not self._snapshot_throttle.due(timestamp_ms):
            return

        def _num(name: str) -> float:
            value = self._account_fields.get(name, 0.0)
            if isinstance(value, bool):
                return 0.0
            if isinstance(value, (int, float)):
                return float(value)
            return 0.0

        try:
            envelope = build_account_snapshot_envelope(
                balance=self._balance,
                equity=self._equity,
                open_risk_pct=_num("openRiskPct"),
                daily_pnl=_num("dailyPnl"),
                daily_loss_cap_pct=_num("dailyLossCapPct"),
                drawdown_pct=_num("drawdownPct"),
                drawdown_gate_pct=_num("drawdownGatePct"),
                open_risk_cap_pct=_num("openRiskCapPct"),
            )
            self._snapshot_throttle.maybe_publish(broadcaster, timestamp_ms, envelope)
        except Exception:
            logger.warning("Equity snapshot emission skipped", exc_info=True)

    def should_persist(self, now_ms: int, *, lifecycle_event: bool = False) -> bool:
        """Return True when a ``live`` doc write is due (throttle + event bypass)."""
        if lifecycle_event:
            return True
        if self._last_persist_ms is None:
            return True
        return now_ms - self._last_persist_ms >= self._persist_interval_ms

    def build_doc(
        self,
        timestamp_ms: int,
        *,
        provenance: Provenance,
        drawdown_pct: float = 0.0,
    ) -> EquityPointDoc:
        """Build the ``equity_curve`` doc for the current fold (no IO)."""
        return EquityPointDoc(
            timestamp=timestamp_ms,
            balance=self._balance,
            equity=self._equity,
            openExposure=self._open_exposure,
            drawdownPct=drawdown_pct,
            provenance=provenance,
        )

    async def maybe_persist(
        self,
        writer: EquityCurveWriter,
        now_ms: int,
        *,
        lifecycle_event: bool = False,
        drawdown_pct: float = 0.0,
    ) -> bool:
        """Write a ``live`` doc when due; return True when a write happened."""
        if not self.should_persist(now_ms, lifecycle_event=lifecycle_event):
            return False
        await writer.append(self.build_doc(now_ms, provenance="live", drawdown_pct=drawdown_pct))
        self._last_persist_ms = now_ms
        return True

    async def reconcile(
        self,
        broker: BrokerClient,
        runtime: EquityObserver,
        writer: EquityCurveWriter | None,
        *,
        now_ms: int,
        drawdown_pct: float = 0.0,
    ) -> ReconcileResult:
        """Correct the baseline from broker truth and feed the runtime gates.

        Reads ``account_info`` + ``positions`` (the only broker calls in this
        module, on the reconcile cadence — never per tick), rebuilds the
        managed set, sets equity to the broker value exactly, feeds
        ``observe_equity``, persists a ``reconciled`` doc when ``writer`` is
        given, and updates the drift warning state.
        """
        account = await broker.account_info()
        broker_positions = await broker.positions()
        live_before = self._equity

        drift = 0.0
        if account.equity > 0:
            drift = abs(live_before - account.equity) / account.equity * 100
        warned = account.equity > 0 and drift >= self._drift_warn_pct

        self._balance = account.balance
        self._positions = {
            position.ticket: ManagedPosition.from_position(position)
            for position in broker_positions
        }
        self._equity = account.equity
        self._swap_total = sum(position.swap for position in self._positions.values())
        # Implied floating keeps the ``balance + floating + swap`` identity
        # exact against broker truth until the next tick refolds it.
        self._floating = self._equity - self._balance - self._swap_total
        self._open_exposure = self._notional(self._positions.values())

        await runtime.observe_equity(account.equity)

        self._drift_pct = drift
        if warned:
            self._drift_warn = True
            self._drift_count += 1
            logger.warning(
                "Equity drift above threshold",
                extra=log_extra(
                    live_equity=live_before,
                    broker_equity=account.equity,
                    drift_pct=drift,
                ),
            )
        else:
            self._drift_warn = False

        if writer is not None:
            await writer.append(
                self.build_doc(now_ms, provenance="reconciled", drawdown_pct=drawdown_pct)
            )
            self._last_persist_ms = now_ms

        return ReconcileResult(
            broker_balance=account.balance,
            broker_equity=account.equity,
            live_equity_before=live_before,
            drift_pct=drift,
            warned=warned,
        )

    def _refold(self, timestamp_ms: int) -> None:
        """Recompute floating/swap/exposure/equity from cached prices."""
        floating = 0.0
        swap_total = 0.0
        for position in self._positions.values():
            swap_total += position.swap
            quote = self._prices.get(position.symbol)
            if quote is None:
                continue
            bid, ask = quote
            spec = self._spec_for(position.symbol)
            if spec is None:
                continue
            floating += floating_for(
                side=position.side,
                volume=position.volume,
                price_open=position.price_open,
                bid=bid,
                ask=ask,
                contract_size=spec.contract_size,
            )
        self._floating = floating
        self._swap_total = swap_total
        self._equity = self._balance + floating + swap_total
        self._open_exposure = self._notional(self._positions.values())
        self._last_tick_ms = timestamp_ms

    def _spec_for(self, symbol: str) -> SymbolSpec | None:
        """Return the contract metadata, or None (debug-logged) when unloaded."""
        try:
            return self._registry.get_spec(symbol)
        except Exception:  # SymbolMissing: unknown symbols contribute 0, never crash ticks
            logger.debug(
                "Missing symbol spec; position excluded from equity fold",
                extra=log_extra(symbol=symbol),
            )
            return None

    def _notional(self, positions: Iterable[ManagedPosition]) -> float:
        """Gross notional ``Σ volume * ref_price * contract_size`` (exposure).

        Delegates to the shared :func:`open_exposure_usd` helper: specs are
        resolved through :meth:`_spec_for` first (preserving the missing-spec
        debug log + skip), then the pure helper does the arithmetic over the
        cached price map.
        """
        managed = list(positions)
        specs = {
            position.symbol: spec
            for position in managed
            if (spec := self._spec_for(position.symbol)) is not None
        }
        return open_exposure_usd(managed, specs, self._prices)


def open_exposure_usd(
    positions: Sequence[ManagedPosition],
    specs: Mapping[str, SymbolSpec],
    prices: Mapping[str, tuple[float, float]],
) -> float:
    """Pure gross-notional helper shared by tests and future publishers."""
    total = 0.0
    for position in positions:
        spec = specs.get(position.symbol)
        if spec is None:
            continue
        quote = prices.get(position.symbol)
        if quote is None:
            ref_price = position.price_open
        else:
            ref_price = quote[0] if position.side == "long" else quote[1]
        total += position.volume * ref_price * spec.contract_size
    return total


__all__ = [
    "EquityCurveWriter",
    "EquityEngine",
    "EquityObserver",
    "EquitySnapshot",
    "ManagedPosition",
    "Provenance",
    "ReconcileResult",
    "floating_for",
    "open_exposure_usd",
]
