"""Single-owner MT5 IPC worker: one thread serializes every MetaTrader5 call.

MetaTrader5 has no push API and the terminal is one shared session, so all IPC
must be serialized. ``Mt5Worker`` owns two daemon threads for the process
lifetime:

* ``_run_loop`` drains a command queue and executes each command against the
  terminal, resolving a ``concurrent.futures.Future`` with the domain value or
  raising the ``app.broker.base`` taxonomy error.
* ``_tick_loop`` polls ``symbol_info_tick`` for every configured symbol and pushes
  deduplicated ``TickData`` onto a bounded queue that ``drain_ticks`` empties.

The ``MetaTrader5`` module is imported lazily and only when no ``Mt5Api`` is
injected, so tests drive the worker with ``tests/fake_mt5.FakeMt5`` and never
touch the terminal.
"""

import logging
import queue
import threading
import time
from collections.abc import Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, NoReturn, Protocol, cast

from app.broker.base import (
    AccountData,
    Bar,
    BrokerAuthError,
    BrokerError,
    BrokerUnavailable,
    DealData,
    OrderRejected,
    PositionData,
    SymbolMissing,
    SymbolNotSelected,
    SymbolSpec,
    TickData,
    TransientIpcError,
    map_mt5_error,
)
from app.logging_setup import log_extra
from app.settings import Settings
from app.timeframes import TIMEFRAME_SECONDS, Timeframe

logger = logging.getLogger(__name__)

MAX_BARS_CHUNK = 60_000
"""Bars per ``copy_rates_from_pos`` call: 60k is the documented reliable window."""

_TICK_QUEUE_MAXSIZE = 10_000
_STOP_TIMEOUT_SECONDS = 5.0
_TICK_BACKOFF_SECONDS = 1.0


class Mt5Api(Protocol):
    """The slice of the ``MetaTrader5`` module surface this worker uses.

    Declared as a protocol so tests inject ``FakeMt5`` and the real module is only
    imported when ``Mt5Worker(api=None)``.
    """

    TIMEFRAME_M1: int
    TIMEFRAME_M5: int
    TIMEFRAME_M15: int
    TIMEFRAME_H1: int
    TIMEFRAME_H4: int
    POSITION_TYPE_BUY: int
    POSITION_TYPE_SELL: int
    TRADE_RETCODE_DONE: int
    TRADE_ACTION_DEAL: int
    TRADE_ACTION_SLTP: int
    ORDER_TYPE_BUY: int
    ORDER_TYPE_SELL: int
    ORDER_FILLING_IOC: int
    ORDER_TIME_GTC: int

    def initialize(self, **kwargs: Any) -> bool: ...

    def login(self, login: int, password: str, server: str) -> bool: ...

    def shutdown(self) -> None: ...

    def last_error(self) -> tuple[int, str]: ...

    def symbol_info(self, symbol: str) -> Any | None: ...

    def symbol_select(self, symbol: str, enable: bool) -> bool: ...

    def symbol_info_tick(self, symbol: str) -> Any | None: ...

    def account_info(self) -> Any | None: ...

    def positions_get(self) -> Any | None: ...

    def history_deals_get(self, dt_from: datetime, dt_to: datetime) -> Any | None: ...

    def copy_rates_from_pos(
        self, symbol: str, timeframe: int, start_pos: int, count: int
    ) -> Any | None: ...

    def copy_rates_range(
        self, symbol: str, timeframe: int, date_from: datetime, date_to: datetime
    ) -> Any | None: ...

    def order_send(self, request: dict[str, Any]) -> Any | None: ...


@dataclass(frozen=True, slots=True)
class Mt5Health:
    """A point-in-time view of the worker's terminal session."""

    connected: bool
    reconnecting: bool
    last_error: tuple[int, str] | None


@dataclass(slots=True)
class _Command:
    """One queued IPC operation and the future its caller is waiting on."""

    op: str
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    future: Future[Any]


def _load_mt5() -> Mt5Api:
    """Import the real terminal module. The only ``MetaTrader5`` import in this file."""
    import MetaTrader5 as mt5  # type: ignore[import-untyped]  # noqa: N813

    return cast(Mt5Api, mt5)


def _time_ms(raw: Any) -> int:
    """Return a millisecond timestamp, preferring ``time_msc`` over ``time``."""
    time_msc = getattr(raw, "time_msc", None)
    if time_msc is not None:
        return int(time_msc)
    return int(raw.time) * 1000


def _utc_ms(server_ms: int, offset_ms: int) -> int:
    """Convert a broker-server epoch in milliseconds to a UTC epoch in milliseconds."""
    return server_ms - offset_ms


def _utc_seconds(server_seconds: int, offset_seconds: int) -> int:
    """Convert a broker-server epoch in seconds to a UTC epoch in seconds."""
    return server_seconds - offset_seconds


def _to_bars(rates: Any, offset_seconds: int = 0) -> list[Bar]:
    """Convert a structured MT5 rate array into chronological ``Bar`` values.

    MT5 stamps every bar with the *broker server* clock; ``offset_seconds`` (the
    server's lead over UTC) is subtracted so ``Bar.time`` is a true UTC epoch.
    """
    times = rates["time"]
    opens = rates["open"]
    highs = rates["high"]
    lows = rates["low"]
    closes = rates["close"]
    volumes = rates["tick_volume"]
    return [
        Bar(
            time=_utc_seconds(int(times[index]), offset_seconds),
            open=float(opens[index]),
            high=float(highs[index]),
            low=float(lows[index]),
            close=float(closes[index]),
            volume=int(volumes[index]),
        )
        for index in range(len(times))
    ]


class Mt5Worker:
    """Owns the terminal session and serializes every MetaTrader5 IPC call.

    Construct with the configured symbols (the first is the history symbol) and
    either an injected ``Mt5Api`` or ``api=None`` to lazily import the real module.
    Call ``start()`` to launch the command and tick threads, then ``connect()`` to
    establish the session. Every public data method returns a ``Future`` resolved
    on the command thread with a domain value or the mapped taxonomy error.
    """

    def __init__(
        self,
        settings: Settings,
        symbols: Sequence[str],
        api: Mt5Api | None = None,
        *,
        init_attempts: int = 5,
        init_retry_seconds: float = 10.0,
    ) -> None:
        self._settings = settings
        self._symbols = tuple(symbols)
        self._api = api
        self._init_attempts = init_attempts
        self._init_retry_seconds = init_retry_seconds
        self._offset_ms = int(round(settings.mt5_server_utc_offset_hours * 3_600_000))
        self._offset_seconds = int(round(settings.mt5_server_utc_offset_hours * 3600))
        self._commands: queue.Queue[_Command | None] = queue.Queue()
        self._ticks: queue.Queue[TickData] = queue.Queue(maxsize=_TICK_QUEUE_MAXSIZE)
        self._tick_lock = threading.Lock()
        self._last_time_msc: dict[str, int] = {}
        self._state_lock = threading.Lock()
        self._running = threading.Event()
        self._connected = False
        self._reconnecting = False
        self._last_error: tuple[int, str] | None = None
        self._run_thread: threading.Thread | None = None
        self._tick_thread: threading.Thread | None = None

    @property
    def _mt5(self) -> Mt5Api:
        """Return the injected API, importing the real module on first use."""
        api = self._api
        if api is None:
            api = _load_mt5()
            self._api = api
        return api

    @property
    def _primary_symbol(self) -> str:
        """The symbol history requests use: the first configured symbol."""
        return self._symbols[0]

    def start(self) -> None:
        """Launch the command and tick threads. Idempotent."""
        if self._run_thread is not None:
            return
        self._running.set()
        self._run_thread = threading.Thread(target=self._run_loop, name="mt5-worker", daemon=True)
        self._tick_thread = threading.Thread(target=self._tick_loop, name="mt5-ticks", daemon=True)
        self._run_thread.start()
        self._tick_thread.start()

    def stop(self) -> None:
        """Stop both threads and release the terminal. Never blocks indefinitely."""
        self._running.clear()
        self._commands.put(None)
        for thread in (self._run_thread, self._tick_thread):
            if thread is not None:
                thread.join(timeout=_STOP_TIMEOUT_SECONDS)
        self._run_thread = None
        self._tick_thread = None
        api = self._api
        if api is not None:
            try:
                api.shutdown()
            except Exception as exc:  # noqa: BLE001 - shutdown is best-effort
                logger.warning("MT5 shutdown failed", extra=log_extra(error=str(exc)))

    def health(self) -> Mt5Health:
        """Return the current session state without touching the terminal."""
        with self._state_lock:
            return Mt5Health(
                connected=self._connected,
                reconnecting=self._reconnecting,
                last_error=self._last_error,
            )

    def drain_ticks(self) -> list[TickData]:
        """Return and clear every queued tick. Non-blocking."""
        drained: list[TickData] = []
        with self._tick_lock:
            while True:
                try:
                    drained.append(self._ticks.get_nowait())
                except queue.Empty:
                    break
        return drained

    def submit(self, op: str, *args: Any, **kwargs: Any) -> Future[Any]:
        """Queue ``op`` for the command thread and return its future."""
        future: Future[Any] = Future()
        self._commands.put(_Command(op=op, args=args, kwargs=kwargs, future=future))
        return future

    def connect(self) -> Future[None]:
        """Establish the terminal session, retrying the init loop."""
        return self.submit("connect")

    def shutdown(self) -> Future[None]:
        """Release the terminal session."""
        return self.submit("shutdown")

    def ensure_symbol(self, symbol: str) -> Future[SymbolSpec]:
        """Make ``symbol`` visible in Market Watch and return its metadata."""
        return self.submit("ensure_symbol", symbol)

    def symbol_info(self, symbol: str) -> Future[SymbolSpec]:
        """Return contract metadata for a visible ``symbol``."""
        return self.submit("symbol_info", symbol)

    def clock_skew_s(self, symbol: str) -> Future[float | None]:
        """Return the broker-clock skew in seconds, or None when unmeasurable."""
        return self.submit("clock_skew_s", symbol)

    def account_info(self) -> Future[AccountData]:
        """Return the current account snapshot."""
        return self.submit("account_info")

    def positions(self) -> Future[list[PositionData]]:
        """Return every open position."""
        return self.submit("positions")

    def deals_by_time(self, start_ms: int, end_ms: int) -> Future[list[DealData]]:
        """Return closed deals whose broker time falls within the window."""
        return self.submit("deals_by_time", start_ms, end_ms)

    def rates_from_pos(self, timeframe: Timeframe, count: int, start: int = 0) -> Future[list[Bar]]:
        """Return ``count`` bars of ``timeframe`` ending ``start`` bars back."""
        return self.submit("rates_from_pos", timeframe, count, start)

    def rates_in_range(
        self, symbol: str, timeframe: Timeframe, utc_from_s: int, utc_to_s: int
    ) -> Future[list[Bar]]:
        """Return bars of ``timeframe`` for ``symbol`` within ``[utc_from_s, utc_to_s]``."""
        return self.submit("rates_in_range", symbol, timeframe, utc_from_s, utc_to_s)

    def last_error(self) -> Future[tuple[int, str] | None]:
        """Return the terminal's last error, or None when it reports no error."""
        return self.submit("last_error")

    def order_send_market(
        self,
        symbol: str,
        side: Literal["long", "short"],
        volume: float,
        sl: float,
        tp: float,
        comment: str = "",
    ) -> Future[int]:
        """Open a market position with SL/TP and return its ticket."""
        return self.submit("order_send_market", symbol, side, volume, sl, tp, comment)

    def close_position(self, ticket: int) -> Future[bool]:
        """Market-close one position; False when the ticket is not open."""
        return self.submit("close_position", ticket)

    def modify_position(self, ticket: int, sl: float, tp: float) -> Future[bool]:
        """Move SL/TP on one position; False when the ticket is not open."""
        return self.submit("modify_position", ticket, sl, tp)

    def _run_loop(self) -> None:
        """Execute queued commands in order until the stop sentinel arrives."""
        while True:
            command = self._commands.get()
            if command is None:
                return
            if not command.future.set_running_or_notify_cancel():
                continue
            try:
                result = self._execute(command.op, command.args, command.kwargs)
            except TransientIpcError as exc:
                self._handle_transient(exc)
                command.future.set_exception(exc)
            except Exception as exc:  # noqa: BLE001 - every failure is raised into the future
                command.future.set_exception(exc)
            else:
                command.future.set_result(result)

    def _execute(self, op: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        """Dispatch one queued operation to its handler."""
        match op:
            case "connect":
                return self._op_connect()
            case "shutdown":
                return self._op_shutdown()
            case "ensure_symbol":
                return self._op_ensure_symbol(*args)
            case "symbol_info":
                return self._op_symbol_info(*args)
            case "clock_skew_s":
                return self._op_clock_skew_s(*args)
            case "account_info":
                return self._op_account_info()
            case "positions":
                return self._op_positions()
            case "deals_by_time":
                return self._op_deals_by_time(*args)
            case "rates_from_pos":
                return self._op_rates_from_pos(*args, **kwargs)
            case "rates_in_range":
                return self._op_rates_in_range(*args, **kwargs)
            case "last_error":
                return self._op_last_error()
            case "order_send_market":
                return self._op_order_send_market(*args, **kwargs)
            case "close_position":
                return self._op_close_position(*args)
            case "modify_position":
                return self._op_modify_position(*args)
            case _:
                raise ValueError(f"Unknown MT5 worker operation: {op!r}")

    def _op_connect(self) -> None:
        self._initialize_session()

    def _op_shutdown(self) -> None:
        self._mt5.shutdown()
        self._update_state(connected=False, reconnecting=False, last_error=None)

    def _op_ensure_symbol(self, symbol: str) -> SymbolSpec:
        api = self._mt5
        info = api.symbol_info(symbol)
        if info is None:
            raise SymbolMissing(f"Symbol {symbol!r} is not offered by the terminal")
        if not bool(info.visible):
            logger.info("Selecting symbol in Market Watch", extra=log_extra(symbol=symbol))
            api.symbol_select(symbol, True)
            info = api.symbol_info(symbol)
            if info is None:
                raise SymbolMissing(f"Symbol {symbol!r} disappeared after selection")
            if not bool(info.visible):
                raise SymbolNotSelected(f"Symbol {symbol!r} is still not in Market Watch")
        return self._symbol_spec_from(info)

    def _op_symbol_info(self, symbol: str) -> SymbolSpec:
        info = self._mt5.symbol_info(symbol)
        if info is None:
            raise SymbolMissing(f"Symbol {symbol!r} is not offered by the terminal")
        if not bool(info.visible):
            raise SymbolNotSelected(f"Symbol {symbol!r} is not in Market Watch")
        return self._symbol_spec_from(info)

    def _op_clock_skew_s(self, symbol: str) -> float | None:
        """Return ``server_stamp - (utc_now + configured)`` in seconds, or None.

        A diagnostic only: it must never raise into the session.

        The quote must advance between two reads 2 s apart: a stale stamp (weekend,
        holiday, wedged feed) looks exactly like a many-hour clock error, so it is
        never an alarm. The 2 s pause is paid once, at boot, on the command thread.
        """
        try:
            first = self._mt5.symbol_info_tick(symbol)
            if first is None:
                return None
            self._sleep(2.0)
            second = self._mt5.symbol_info_tick(symbol)
            if second is None:
                return None
            if int(second.time_msc) <= int(first.time_msc):
                return None
            return float(second.time) - (time.time() + self._offset_ms / 1000.0)
        except Exception:  # noqa: BLE001 - a diagnostic must not break the session
            return None

    def _op_account_info(self) -> AccountData:
        account = self._mt5.account_info()
        if account is None:
            self._raise_last_error("account_info")
        return self._account_from(account)

    def _op_positions(self) -> list[PositionData]:
        raw = self._mt5.positions_get()
        if raw is None:
            self._raise_last_error("positions_get")
        return [self._position_from(position) for position in raw]

    def _op_deals_by_time(self, start_ms: int, end_ms: int) -> list[DealData]:
        # MT5 filters history against the broker *server* clock, while the caller
        # window is true UTC; shift the window onto the server clock first.
        dt_from = datetime.fromtimestamp((start_ms + self._offset_ms) / 1000, tz=UTC)
        dt_to = datetime.fromtimestamp((end_ms + self._offset_ms) / 1000, tz=UTC)
        raw = self._mt5.history_deals_get(dt_from, dt_to)
        if raw is None:
            self._raise_last_error("history_deals_get")
        return [self._deal_from(deal) for deal in raw]

    def _op_rates_from_pos(self, timeframe: Timeframe, count: int, start: int = 0) -> list[Bar]:
        api = self._mt5
        symbol = self._primary_symbol
        tf = self._timeframe_value(timeframe)
        chunks: list[list[Bar]] = []
        position = start
        remaining = count
        while remaining > 0:
            size = min(remaining, MAX_BARS_CHUNK)
            raw = api.copy_rates_from_pos(symbol, tf, position, size)
            if raw is None:
                if chunks:
                    logger.warning(
                        "copy_rates_from_pos past history end; returning collected bars",
                        extra=log_extra(symbol=symbol, timeframe=timeframe, start_pos=position),
                    )
                    break
                self._raise_last_error("copy_rates_from_pos")
            if len(raw) == 0:
                break
            logger.debug(
                "Fetched rate chunk",
                extra=log_extra(symbol=symbol, timeframe=timeframe, start_pos=position),
            )
            chunks.append(_to_bars(raw, self._offset_seconds))
            position += len(raw)
            remaining -= len(raw)
        return [bar for chunk in reversed(chunks) for bar in chunk]

    def _op_rates_in_range(
        self, symbol: str, timeframe: Timeframe, utc_from_s: int, utc_to_s: int
    ) -> list[Bar]:
        api = self._mt5
        tf = self._timeframe_value(timeframe)
        tf_seconds = TIMEFRAME_SECONDS[timeframe]
        if utc_from_s > utc_to_s:
            return []
        # MT5 interprets range bounds on the broker *server* clock while the
        # caller's window is true UTC, so shift the bounds onto the server clock
        # first; returned bars are shifted back to UTC by ``_to_bars`` and
        # filtered against the original UTC window.
        server_from = utc_from_s + self._offset_seconds
        server_to = utc_to_s + self._offset_seconds
        date_to = datetime.fromtimestamp(server_to, tz=UTC)
        cursor = datetime.fromtimestamp(server_from, tz=UTC)
        collected: list[Bar] = []
        while True:
            chunk_end_ts = cursor.timestamp() + MAX_BARS_CHUNK * tf_seconds
            chunk_end = date_to if chunk_end_ts >= date_to.timestamp() else datetime.fromtimestamp(
                chunk_end_ts, tz=UTC
            )
            raw = api.copy_rates_range(symbol, tf, cursor, chunk_end)
            if raw is None:
                self._raise_last_error("copy_rates_range")
            if len(raw) == 0:
                break
            logger.debug(
                "Fetched rate range chunk",
                extra=log_extra(symbol=symbol, timeframe=timeframe),
            )
            bars = [
                bar
                for bar in _to_bars(raw, self._offset_seconds)
                if utc_from_s <= bar.time <= utc_to_s
            ]
            if not bars:
                last_server = int(raw["time"][-1])
                if last_server >= server_to:
                    break
                cursor = datetime.fromtimestamp(last_server + tf_seconds, tz=UTC)
                if cursor > date_to:
                    break
                continue
            collected.extend(bars)
            if bars[-1].time >= utc_to_s:
                break
            next_cursor = datetime.fromtimestamp(
                bars[-1].time + self._offset_seconds + tf_seconds, tz=UTC
            )
            if next_cursor <= cursor:
                break
            cursor = next_cursor
            if cursor > date_to:
                break
        return collected

    def _op_last_error(self) -> tuple[int, str] | None:
        code, message = self._mt5.last_error()
        if int(code) == 0:
            return None
        return (int(code), str(message))

    def _op_order_send_market(
        self,
        symbol: str,
        side: Literal["long", "short"],
        volume: float,
        sl: float,
        tp: float,
        comment: str = "",
    ) -> int:
        api = self._mt5
        request: dict[str, Any] = {
            "action": api.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": volume,
            "type": api.ORDER_TYPE_BUY if side == "long" else api.ORDER_TYPE_SELL,
            "sl": sl,
            "tp": tp,
            "type_filling": api.ORDER_FILLING_IOC,
            "type_time": api.ORDER_TIME_GTC,
            "comment": comment,
        }
        result = api.order_send(request)
        if result is None:
            self._raise_last_error(f"order_send {symbol}")
        retcode = int(result.retcode)
        if retcode != api.TRADE_RETCODE_DONE:
            raise OrderRejected(
                retcode, str(result.comment), context=f"order_send_market {symbol} {side}"
            )
        return int(result.order)

    def _op_close_position(self, ticket: int) -> bool:
        api = self._mt5
        raw = api.positions_get()
        if raw is None:
            self._raise_last_error("positions_get")
        position = next((item for item in raw if int(item.ticket) == ticket), None)
        if position is None:
            return False
        closing_side: Literal["long", "short"] = (
            "short" if int(position.type) == api.POSITION_TYPE_BUY else "long"
        )
        request: dict[str, Any] = {
            "action": api.TRADE_ACTION_DEAL,
            "symbol": str(position.symbol),
            "volume": float(position.volume),
            "type": api.ORDER_TYPE_SELL if closing_side == "short" else api.ORDER_TYPE_BUY,
            "position": ticket,
            "sl": 0.0,
            "tp": 0.0,
            "type_filling": api.ORDER_FILLING_IOC,
            "type_time": api.ORDER_TIME_GTC,
            "comment": "close",
        }
        result = api.order_send(request)
        if result is None:
            self._raise_last_error(f"close_position {ticket}")
        retcode = int(result.retcode)
        if retcode != api.TRADE_RETCODE_DONE:
            raise OrderRejected(retcode, str(result.comment), context=f"close_position {ticket}")
        return True

    def _op_modify_position(self, ticket: int, sl: float, tp: float) -> bool:
        api = self._mt5
        raw = api.positions_get()
        if raw is None:
            self._raise_last_error("positions_get")
        position = next((item for item in raw if int(item.ticket) == ticket), None)
        if position is None:
            return False
        request: dict[str, Any] = {
            "action": api.TRADE_ACTION_SLTP,
            "symbol": str(position.symbol),
            "position": ticket,
            "sl": sl,
            "tp": tp,
        }
        result = api.order_send(request)
        if result is None:
            self._raise_last_error(f"modify_position {ticket}")
        retcode = int(result.retcode)
        if retcode != api.TRADE_RETCODE_DONE:
            raise OrderRejected(retcode, str(result.comment), context=f"modify_position {ticket}")
        return True

    def _initialize_session(self) -> None:
        """Run the init/login/retry loop, mirroring ``scripts/mt5_session.py``."""
        api = self._mt5
        kwargs: dict[str, Any] = {}
        terminal_path = self._settings.mt5_terminal_path
        if terminal_path and Path(terminal_path).is_file():
            kwargs["path"] = terminal_path
        last_error: tuple[int, str] | None = None
        for attempt in range(1, self._init_attempts + 1):
            if api.initialize(**kwargs):
                self._login_if_configured(api)
                self._update_state(connected=True, reconnecting=False, last_error=None)
                logger.info("MT5 session initialized", extra=log_extra(attempt=attempt))
                return
            last_error = api.last_error()
            api.shutdown()
            logger.warning(
                "MT5 initialize failed",
                extra=log_extra(attempt=attempt, error=last_error),
            )
            if attempt < self._init_attempts:
                time.sleep(self._init_retry_seconds)
        self._update_state(connected=False, reconnecting=False, last_error=last_error)
        raise BrokerUnavailable(
            f"MT5 initialize failed after {self._init_attempts} attempts: {last_error}"
        )

    def _login_if_configured(self, api: Mt5Api) -> None:
        """Log in only when full credentials are configured; otherwise reuse the session."""
        login = self._settings.mt5_login
        password = self._settings.mt5_password
        server = self._settings.mt5_server
        if (
            login is None
            or password is None
            or server is None
            or not password.strip()
            or not server.strip()
        ):
            logger.info("MT5 credentials not configured; using the terminal's logged-in account")
            return
        if not api.login(login, password, server):
            code, message = api.last_error()
            raise BrokerAuthError(
                f"MT5 login failed for account {login}: code={code} message={message!r}"
            )

    def _handle_transient(self, exc: TransientIpcError) -> None:
        """Mark the session reconnecting and re-run the init loop after an IPC failure."""
        with self._state_lock:
            self._connected = False
            self._reconnecting = True
            self._last_error = (-1, str(exc))
        logger.warning("MT5 IPC failure; reconnecting", extra=log_extra(error=str(exc)))
        try:
            self._initialize_session()
        except BrokerError as retry_exc:
            logger.error("MT5 reconnect failed", extra=log_extra(error=str(retry_exc)))

    def _tick_loop(self) -> None:
        """Poll every configured symbol until stopped; never raises."""
        api = self._mt5
        interval = max(self._settings.tick_poll_ms, 1) / 1000
        while self._running.is_set():
            failed = False
            for symbol in self._symbols:
                if not self._running.is_set():
                    break
                if not self._poll_symbol(api, symbol):
                    failed = True
            self._sleep(_TICK_BACKOFF_SECONDS if failed else interval)

    def _sleep(self, seconds: float) -> None:
        """Sleep ``seconds``, waking early when the worker is stopped."""
        deadline = time.monotonic() + seconds
        while self._running.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 0.05))

    def _poll_symbol(self, api: Mt5Api, symbol: str) -> bool:
        """Emit one deduplicated tick for ``symbol``; False when the call failed."""
        try:
            tick = api.symbol_info_tick(symbol)
            if tick is None:
                return True
            epoch_ms = int(tick.time_msc)
            name = str(getattr(tick, "symbol", None) or symbol)
            bid = float(tick.bid)
            ask = float(tick.ask)
        except Exception as exc:  # noqa: BLE001 - a poll failure must never kill the thread
            self._record_failure(api, symbol, exc)
            return False
        with self._tick_lock:
            if epoch_ms <= self._last_time_msc.get(symbol, -1):
                return True
            self._last_time_msc[symbol] = epoch_ms
            try:
                self._ticks.put_nowait(
                    TickData(
                        symbol=name,
                        epoch_ms=_utc_ms(epoch_ms, self._offset_ms),
                        bid=bid,
                        ask=ask,
                    )
                )
            except queue.Full:
                logger.warning("Tick queue full; dropping tick", extra=log_extra(symbol=symbol))
        return True

    def _record_failure(self, api: Mt5Api, symbol: str, exc: BaseException) -> None:
        """Mark the session unhealthy after a failed tick poll."""
        try:
            code, message = api.last_error()
        except Exception:  # noqa: BLE001 - last_error is diagnostic only
            code, message = -1, str(exc)
        with self._state_lock:
            self._connected = False
            self._last_error = (int(code), str(message))
        logger.warning("MT5 tick poll failed", extra=log_extra(symbol=symbol, error=str(exc)))

    def _update_state(
        self,
        *,
        connected: bool,
        reconnecting: bool,
        last_error: tuple[int, str] | None,
    ) -> None:
        with self._state_lock:
            self._connected = connected
            self._reconnecting = reconnecting
            self._last_error = last_error

    def _raise_last_error(self, context: str) -> NoReturn:
        """Raise the taxonomy error for the terminal's current ``last_error()``."""
        code, message = self._mt5.last_error()
        logger.error(
            "MT5 call returned no data",
            extra=log_extra(context=context, code=code, broker_message=message),
        )
        raise map_mt5_error(int(code), str(message))

    def _timeframe_value(self, timeframe: Timeframe) -> int:
        api = self._mt5
        return {
            "M1": api.TIMEFRAME_M1,
            "M5": api.TIMEFRAME_M5,
            "M15": api.TIMEFRAME_M15,
            "H1": api.TIMEFRAME_H1,
            "H4": api.TIMEFRAME_H4,
        }[timeframe]

    def _symbol_spec_from(self, info: Any) -> SymbolSpec:
        return SymbolSpec(
            symbol=str(info.name),
            digits=int(info.digits),
            point=float(info.point),
            contract_size=float(info.trade_contract_size),
            tick_value=float(info.trade_tick_value),
            volume_min=float(info.volume_min),
            volume_step=float(info.volume_step),
            visible=bool(info.visible),
        )

    def _position_from(self, position: Any) -> PositionData:
        return PositionData(
            ticket=int(position.ticket),
            symbol=str(position.symbol),
            side="long" if int(position.type) == self._mt5.POSITION_TYPE_BUY else "short",
            volume=float(position.volume),
            price_open=float(position.price_open),
            sl=float(position.sl),
            tp=float(position.tp),
            time_ms=_utc_ms(_time_ms(position), self._offset_ms),
            profit=float(position.profit),
            swap=float(position.swap),
        )

    def _account_from(self, account: Any) -> AccountData:
        return AccountData(
            login=int(account.login),
            balance=float(account.balance),
            equity=float(account.equity),
            margin=float(account.margin),
            currency=str(account.currency),
            server=str(account.server),
        )

    def _deal_from(self, deal: Any) -> DealData:
        return DealData(
            ticket=int(deal.ticket),
            position_id=int(deal.position_id),
            symbol=str(deal.symbol),
            side="long" if int(deal.type) == self._mt5.POSITION_TYPE_BUY else "short",
            volume=float(deal.volume),
            price=float(deal.price),
            profit=float(deal.profit),
            time_ms=_utc_ms(_time_ms(deal), self._offset_ms),
        )


__all__ = ["MAX_BARS_CHUNK", "Mt5Api", "Mt5Health", "Mt5Worker"]
