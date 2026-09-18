"""Broker interface spine: the ``BrokerClient`` protocol, domain value types, and
the error taxonomy every MT5-touching module must translate into.

This module is the frozen boundary between the rest of the application and the
broker. Nothing here imports MetaTrader5 or performs IO: only
``app/broker/mt5_worker.py`` and ``app/broker/mt5_client.py`` may touch the
terminal, and they must convert raw MT5 tuples into the dataclasses and errors
defined below. Everything else (ingestion, services, routes, tests) codes against
this module alone.
"""

from dataclasses import dataclass
from typing import ClassVar, Literal, Protocol

from app.timeframes import Timeframe


class BrokerError(Exception):
    """Base class for every broker failure the application handles.

    ``retryable`` is a class attribute so callers branch on the error *type*
    without isinstance chains or string matching.
    """

    retryable: ClassVar[bool] = False


class BrokerUnavailable(BrokerError):  # noqa: N818 - taxonomy name is part of the frozen interface
    """The terminal or its IPC channel is not usable right now."""

    retryable: ClassVar[bool] = True


class BrokerAuthError(BrokerError):
    """Credentials were rejected or the session is not authorized."""


class SymbolMissing(BrokerError):  # noqa: N818 - taxonomy name is part of the frozen interface
    """The broker does not offer this symbol at all."""


class SymbolNotSelected(BrokerError):  # noqa: N818 - taxonomy name is part of the frozen interface
    """The symbol exists but is not in Market Watch and could not be selected."""


class MarketClosed(BrokerError):  # noqa: N818 - taxonomy name is part of the frozen interface
    """The market is closed, so no quotes are available for the request."""


class OrderRejected(BrokerError):  # noqa: N818 - taxonomy name is part of the frozen interface
    """A trade request was refused by the trade server.

    Carries the raw MT5 return code and comment so callers can log the exact
    broker reason; the exception message already includes both.
    """

    def __init__(self, retcode: int, comment: str, *, context: str = "") -> None:
        self.retcode = retcode
        self.comment = comment
        self.context = context
        message = f"Order rejected: retcode={retcode} comment={comment!r}"
        if context:
            message = f"{message} context={context!r}"
        super().__init__(message)


class TransientIpcError(BrokerError):
    """A retryable IPC failure, typically the ``(-10005, 'IPC timeout')`` case
    observed while the terminal is applying a LiveUpdate."""

    retryable: ClassVar[bool] = True


@dataclass(frozen=True, slots=True)
class Bar:
    """One OHLC bar. ``time`` is the bar's OPEN time as Unix seconds (UTC)."""

    time: int
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass(frozen=True, slots=True)
class TickData:
    """One quote snapshot for a symbol."""

    symbol: str
    epoch_ms: int
    bid: float
    ask: float


@dataclass(frozen=True, slots=True)
class SymbolSpec:
    """Contract metadata read from the broker; never hardcoded by callers."""

    symbol: str
    digits: int
    point: float
    contract_size: float
    tick_value: float
    volume_min: float
    volume_step: float
    visible: bool


@dataclass(frozen=True, slots=True)
class PositionData:
    """An open position. Keyed by ticket, never by symbol (hedging accounts)."""

    ticket: int
    symbol: str
    side: Literal["long", "short"]
    volume: float
    price_open: float
    sl: float
    tp: float
    time_ms: int
    profit: float
    swap: float


@dataclass(frozen=True, slots=True)
class AccountData:
    """Account snapshot used by the account service."""

    login: int
    balance: float
    equity: float
    margin: float
    currency: str
    server: str


@dataclass(frozen=True, slots=True)
class DealData:
    """A closed deal from MT5 history, used for best-effort close detection."""

    ticket: int
    position_id: int
    symbol: str
    side: Literal["long", "short"]
    volume: float
    price: float
    profit: float
    time_ms: int


class BrokerClient(Protocol):
    """The only broker surface the rest of the application may depend on.

    All methods are async and must not block the event loop; the real
    implementation marshals each call onto the single MT5 worker thread.
    Implementations translate MT5 failures into the taxonomy above.
    """

    async def connect(self) -> None:
        """Establish the terminal session. Idempotent."""
        ...

    async def shutdown(self) -> None:
        """Release the terminal session. Idempotent."""
        ...

    async def ensure_symbol(self, symbol: str) -> SymbolSpec:
        """Make ``symbol`` available in Market Watch, selecting it if hidden."""
        ...

    async def symbol_info(self, symbol: str) -> SymbolSpec:
        """Return contract metadata for ``symbol``."""
        ...

    async def account_info(self) -> AccountData:
        """Return the current account snapshot."""
        ...

    async def positions(self) -> list[PositionData]:
        """Return all open positions."""
        ...

    async def deals_by_time(self, start_ms: int, end_ms: int) -> list[DealData]:
        """Return closed deals whose broker time falls within the window (ms)."""
        ...

    async def rates_from_pos(self, timeframe: Timeframe, count: int, start: int = 0) -> list[Bar]:
        """Return ``count`` bars of ``timeframe`` ending ``start`` bars back."""
        ...

    async def last_error(self) -> tuple[int, str] | None:
        """Return the broker's last ``(code, message)`` pair, or None."""
        ...

    async def order_send_market(
        self,
        symbol: str,
        side: Literal["long", "short"],
        volume: float,
        sl: float,
        tp: float,
        comment: str = "",
    ) -> int:
        """Open a market position with SL/TP and return its ticket."""
        ...

    async def close_position(self, ticket: int) -> bool:
        """Market-close one position; False when the ticket is not open."""
        ...

    async def modify_position(self, ticket: int, sl: float, tp: float) -> bool:
        """Move SL/TP on one position; False when the ticket is not open."""
        ...


# MT5 error codes. Positive 10000-10099 values are the trade-server return code
# family (order/trade requests); the negative -100xx values are terminal/IPC
# failures. Codes here are what the Python API surfaces through last_error().
TRANSIENT_IPC_CODES: frozenset[int] = frozenset({-10005, -10004, -10003})
UNAVAILABLE_CODES: frozenset[int] = frozenset({-10001})
SYMBOL_MISSING_CODES: frozenset[int] = frozenset({4301})
SYMBOL_NOT_SELECTED_CODES: frozenset[int] = frozenset({4302})
MARKET_CLOSED_CODES: frozenset[int] = frozenset({10018, 10021})
TRADE_RETCODE_MIN = 10000
TRADE_RETCODE_MAX = 10099

_TRANSIENT_KEYWORDS: tuple[str, ...] = ("timeout", "timed out", "ipc")
_UNAVAILABLE_KEYWORDS: tuple[str, ...] = ("initialize", "not initialized")
_SYMBOL_MISSING_KEYWORDS: tuple[str, ...] = ("unknown symbol",)
_SYMBOL_NOT_SELECTED_KEYWORDS: tuple[str, ...] = ("not selected", "market watch")
_MARKET_CLOSED_KEYWORDS: tuple[str, ...] = ("market closed", "no quotes")


def _contains_any(message: str, keywords: tuple[str, ...]) -> bool:
    lowered = message.lower()
    return any(keyword in lowered for keyword in keywords)


def map_mt5_error(code: int, message: str) -> BrokerError:
    """Classify a raw MT5 ``(code, message)`` pair into the error taxonomy.

    Pure and total: it always returns an exception to raise and never raises
    itself, so an unmapped code degrades to ``BrokerUnavailable`` rather than
    leaking a raw MT5 error into the application.

    Resolution order (first match wins):

    1. Explicit code sets for IPC/terminal, symbol, and market-closed families.
    2. Message keywords, so a vague code still classifies on the terminal's text.
    3. The trade-server retcode range 10000-10099, which is by definition an
       order rejection and therefore carries retcode + comment.
    4. Fallback: ``BrokerUnavailable``.
    """
    if code in TRANSIENT_IPC_CODES:
        return TransientIpcError(f"IPC failure: code={code} message={message!r}")
    if code in UNAVAILABLE_CODES:
        return BrokerUnavailable(f"Terminal unavailable: code={code} message={message!r}")
    if code in SYMBOL_MISSING_CODES:
        return SymbolMissing(f"Symbol missing: code={code} message={message!r}")
    if code in SYMBOL_NOT_SELECTED_CODES:
        return SymbolNotSelected(f"Symbol not selected: code={code} message={message!r}")
    if code in MARKET_CLOSED_CODES:
        return MarketClosed(f"Market closed: code={code} message={message!r}")
    if _contains_any(message, _TRANSIENT_KEYWORDS):
        return TransientIpcError(f"IPC failure: code={code} message={message!r}")
    if _contains_any(message, _SYMBOL_MISSING_KEYWORDS):
        return SymbolMissing(f"Symbol missing: code={code} message={message!r}")
    if _contains_any(message, _SYMBOL_NOT_SELECTED_KEYWORDS):
        return SymbolNotSelected(f"Symbol not selected: code={code} message={message!r}")
    if _contains_any(message, _MARKET_CLOSED_KEYWORDS):
        return MarketClosed(f"Market closed: code={code} message={message!r}")
    if _contains_any(message, _UNAVAILABLE_KEYWORDS):
        return BrokerUnavailable(f"Terminal unavailable: code={code} message={message!r}")
    if TRADE_RETCODE_MIN <= code <= TRADE_RETCODE_MAX:
        return OrderRejected(code, message, context="map_mt5_error")
    return BrokerUnavailable(f"Unmapped broker error: code={code} message={message!r}")


__all__ = [
    "MARKET_CLOSED_CODES",
    "SYMBOL_MISSING_CODES",
    "SYMBOL_NOT_SELECTED_CODES",
    "TRANSIENT_IPC_CODES",
    "TRADE_RETCODE_MAX",
    "TRADE_RETCODE_MIN",
    "UNAVAILABLE_CODES",
    "AccountData",
    "Bar",
    "BrokerAuthError",
    "BrokerClient",
    "BrokerError",
    "BrokerUnavailable",
    "DealData",
    "MarketClosed",
    "OrderRejected",
    "PositionData",
    "SymbolMissing",
    "SymbolNotSelected",
    "SymbolSpec",
    "TickData",
    "TransientIpcError",
    "map_mt5_error",
]
