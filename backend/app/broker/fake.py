"""In-memory ``BrokerClient`` for tests: every taxonomy case reproducible with no MT5.

Deterministic and dependency-free. Script the state you need by mutating the
public attributes (``account``, ``open_positions``, ``deals``, ``rates``, ``specs``)
and inject failures with ``fail_with``, which maps a method name to the exception
that method should raise::

    broker.fail_with["positions"] = TransientIpcError("IPC timeout")
    broker.fail_with["account_info"] = MarketClosed("no quotes")

Symbol semantics mirror the real broker: metadata lives in ``specs`` keyed by the
exact symbol name, a hidden spec (``visible=False``) raises ``SymbolNotSelected``
until ``ensure_symbol`` selects it, and an unknown name raises ``SymbolMissing``.
No ticks is not an error — the read methods return empty lists, matching §5.3.
"""

from dataclasses import replace
from typing import Literal

from app.broker.base import (
    AccountData,
    Bar,
    BrokerClient,
    BrokerError,
    BrokerUnavailable,
    DealData,
    OrderRejected,
    PositionData,
    SymbolMissing,
    SymbolNotSelected,
    SymbolSpec,
    TickData,
)
from app.timeframes import Timeframe

DEFAULT_ORDER_REJECTION: tuple[int, str] = (10009, "FakeBroker: scripted order rejection")

FIRST_FAKE_TICKET = 1000


def make_spec(
    symbol: str,
    *,
    digits: int = 2,
    point: float = 0.01,
    contract_size: float = 100.0,
    tick_value: float = 1.0,
    volume_min: float = 0.01,
    volume_step: float = 0.01,
    visible: bool = True,
) -> SymbolSpec:
    """Build a ``SymbolSpec`` with gold-like defaults, for test registries."""
    return SymbolSpec(
        symbol=symbol,
        digits=digits,
        point=point,
        contract_size=contract_size,
        tick_value=tick_value,
        volume_min=volume_min,
        volume_step=volume_step,
        visible=visible,
    )


class FakeBroker(BrokerClient):
    """A scripted, in-memory broker used by the whole test suite.

    Starts connected so tests can call it immediately; ``shutdown()`` models a
    terminal outage and makes every data call raise ``BrokerUnavailable`` until
    ``connect()`` is called again.
    """

    def __init__(self, *, connected: bool = True) -> None:
        self.connected = connected
        self.account = AccountData(
            login=0, balance=0.0, equity=0.0, margin=0.0, currency="USD", server="FakeBroker"
        )
        self.open_positions: list[PositionData] = []
        self.deals: list[DealData] = []
        self.rates: dict[Timeframe, list[Bar]] = {}
        self.specs: dict[str, SymbolSpec] = {}
        self.fail_with: dict[str, BrokerError] = {}
        self.last_error_value: tuple[int, str] | None = None
        self.pushed_ticks: list[TickData] = []
        self.closed_tickets: list[int] = []
        self.modifies: list[tuple[int, float, float]] = []
        self.orders_sent: list[tuple[str, Literal["long", "short"], float, float, float, str]] = []
        self.order_rejection: tuple[int, str] | None = DEFAULT_ORDER_REJECTION
        self.connect_calls = 0
        self.shutdown_calls = 0
        self._next_ticket = FIRST_FAKE_TICKET

    def _maybe_fail(self, method: str) -> None:
        error = self.fail_with.get(method)
        if error is not None:
            raise error

    def _require_connection(self, method: str) -> None:
        if not self.connected:
            raise BrokerUnavailable(f"FakeBroker disconnected: {method} unavailable")

    def _check(self, method: str) -> None:
        self._require_connection(method)
        self._maybe_fail(method)

    def _register_spec(self, spec: SymbolSpec) -> SymbolSpec:
        self.specs[spec.symbol] = spec
        return spec

    def hidden(self, symbol: str) -> SymbolSpec:
        """Register ``symbol`` as hidden (present but not in Market Watch)."""
        return self._register_spec(make_spec(symbol, visible=False))

    async def connect(self) -> None:
        self._maybe_fail("connect")
        self.connected = True
        self.connect_calls += 1

    async def shutdown(self) -> None:
        self._maybe_fail("shutdown")
        self.connected = False
        self.shutdown_calls += 1

    async def ensure_symbol(self, symbol: str) -> SymbolSpec:
        self._check("ensure_symbol")
        spec = self.specs.get(symbol)
        if spec is None:
            raise SymbolMissing(f"Symbol {symbol!r} is not offered by FakeBroker")
        if not spec.visible:
            spec = self._register_spec(replace(spec, visible=True))
        return spec

    async def symbol_info(self, symbol: str) -> SymbolSpec:
        self._check("symbol_info")
        spec = self.specs.get(symbol)
        if spec is None:
            raise SymbolMissing(f"Symbol {symbol!r} is not offered by FakeBroker")
        if not spec.visible:
            raise SymbolNotSelected(f"Symbol {symbol!r} exists but is not in Market Watch")
        return spec

    async def account_info(self) -> AccountData:
        self._check("account_info")
        return self.account

    async def positions(self) -> list[PositionData]:
        self._check("positions")
        return list(self.open_positions)

    async def deals_by_time(self, start_ms: int, end_ms: int) -> list[DealData]:
        self._check("deals_by_time")
        return [deal for deal in self.deals if start_ms <= deal.time_ms <= end_ms]

    async def rates_from_pos(self, timeframe: Timeframe, count: int, start: int = 0) -> list[Bar]:
        self._check("rates_from_pos")
        bars = self.rates.get(timeframe, [])
        end = len(bars) - start
        if end <= 0:
            return []
        begin = max(0, end - count)
        return list(bars[begin:end])

    async def last_error(self) -> tuple[int, str] | None:
        self._check("last_error")
        return self.last_error_value

    async def order_send_market(
        self,
        symbol: str,
        side: Literal["long", "short"],
        volume: float,
        sl: float,
        tp: float,
        comment: str = "",
    ) -> int:
        self._check("order_send_market")
        self.orders_sent.append((symbol, side, volume, sl, tp, comment))
        if self.order_rejection is not None:
            retcode, reason = self.order_rejection
            raise OrderRejected(retcode, reason, context=f"order_send_market {symbol} {side}")
        ticket = self._next_ticket
        self._next_ticket += 1
        self.open_positions.append(
            PositionData(
                ticket=ticket,
                symbol=symbol,
                side=side,
                volume=volume,
                price_open=0.0,
                sl=sl,
                tp=tp,
                time_ms=0,
                profit=0.0,
                swap=0.0,
            )
        )
        return ticket

    async def close_position(self, ticket: int) -> bool:
        self._check("close_position")
        for index, position in enumerate(self.open_positions):
            if position.ticket == ticket:
                del self.open_positions[index]
                self.closed_tickets.append(ticket)
                return True
        return False

    async def modify_position(self, ticket: int, sl: float, tp: float) -> bool:
        self._check("modify_position")
        for index, position in enumerate(self.open_positions):
            if position.ticket == ticket:
                self.open_positions[index] = replace(position, sl=sl, tp=tp)
                self.modifies.append((ticket, sl, tp))
                return True
        return False

    def push_tick(self, tick: TickData) -> None:
        """Queue a tick for a later wave's ingestion test to drain."""
        self.pushed_ticks.append(tick)

    def drain_ticks(self) -> list[TickData]:
        """Return and clear the queued ticks."""
        drained = list(self.pushed_ticks)
        self.pushed_ticks.clear()
        return drained


__all__ = ["DEFAULT_ORDER_REJECTION", "FIRST_FAKE_TICKET", "FakeBroker", "make_spec"]
