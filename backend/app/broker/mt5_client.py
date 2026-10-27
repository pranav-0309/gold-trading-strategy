"""Async ``BrokerClient`` facade over the single-owner ``Mt5Worker`` thread.

Every protocol method marshals onto the worker's command thread and awaits the
returned ``concurrent.futures.Future`` through ``asyncio.wrap_future``, so the
event loop is never blocked and no caller ever touches MetaTrader5 directly.
Contract metadata returned by ``ensure_symbol`` is cached in a ``SymbolRegistry``
at connect time; later phases read it through ``spec_for`` instead of re-querying
the terminal.

Connect semantics: the gold symbol is load-bearing, so a ``SymbolMissing`` or
``SymbolNotSelected`` failure on it propagates and stops boot. Any other
configured symbol (the dollar index) degrades to a warning and is skipped.
"""

import asyncio
import logging
from collections.abc import Sequence
from concurrent.futures import Future
from typing import Literal

from app.broker.base import (
    AccountData,
    Bar,
    BrokerClient,
    BrokerError,
    DealData,
    PositionData,
    SymbolSpec,
    TickData,
)
from app.broker.clock import ClockOffset, check_clock_offset
from app.broker.mt5_worker import Mt5Health, Mt5Worker
from app.broker.symbols import SymbolMap, SymbolRegistry
from app.logging_setup import log_extra
from app.settings import Settings
from app.timeframes import Timeframe

logger = logging.getLogger(__name__)


async def _resolve[T](future: Future[T]) -> T:
    """Await a worker future without blocking the event loop."""
    return await asyncio.wrap_future(future)


class Mt5Client(BrokerClient):
    """The application's only async broker surface, backed by one MT5 thread.

    Construct with the configured symbols and either an injected ``Mt5Worker``
    (tests) or ``worker=None`` to build one over the real terminal. ``connect``
    starts the worker, establishes the session, and caches each symbol's live
    contract metadata in the registry.
    """

    def __init__(
        self,
        settings: Settings,
        symbols: Sequence[str],
        worker: Mt5Worker | None = None,
    ) -> None:
        self._settings = settings
        self._symbols = tuple(symbols)
        self._worker = worker if worker is not None else Mt5Worker(settings, symbols)
        self._registry = SymbolRegistry(symbol_map=SymbolMap.from_settings(settings))
        self._shutdown = False
        self._clock_offset: ClockOffset | None = None

    async def connect(self) -> None:
        """Start the worker, establish the session, and cache symbol metadata.

        The gold symbol must load or boot fails; every other symbol is best-effort.
        """
        self._worker.start()
        await _resolve(self._worker.connect())
        for symbol in self._symbols:
            try:
                spec = await self.ensure_symbol(symbol)
            except BrokerError as exc:
                if symbol == self._settings.mt5_symbol_gold:
                    raise
                logger.warning(
                    "Skipping symbol after ensure_symbol failed",
                    extra=log_extra(symbol=symbol, error=str(exc)),
                )
                continue
            self._registry.set_spec(spec)
        # One diagnostic read of the raw server stamp: a broker offset change shifts
        # every broker-time window (08:30 entry, 09:15 exit, FRIDAY_CUTOFF).
        try:
            skew = await asyncio.wait_for(
                _resolve(self._worker.clock_skew_s(self._symbols[0])), timeout=10.0
            )
        except TimeoutError:
            logger.warning("broker clock check timed out; offset unmeasured")
        except Exception as exc:  # noqa: BLE001 - a diagnostic must not fail boot
            logger.warning("Broker clock offset read failed", extra=log_extra(error=str(exc)))
        else:
            self._clock_offset = check_clock_offset(
                skew_seconds=skew,
                expected_hours=self._settings.mt5_server_utc_offset_hours,
            )
            if self._clock_offset is not None and not self._clock_offset.ok:
                logger.error(
                    "Broker clock offset drift: server is %+.1f min from the configured "
                    "UTC%+g (observed UTC%+g); every broker-time window is shifted",
                    self._clock_offset.skew_minutes,
                    self._clock_offset.expected_hours,
                    self._clock_offset.observed_hours,
                    extra=log_extra(
                        symbol=self._symbols[0],
                        skew_minutes=self._clock_offset.skew_minutes,
                        expected_offset_hours=self._clock_offset.expected_hours,
                    ),
                )

    async def shutdown(self) -> None:
        """Release the session and stop the worker threads. Idempotent."""
        if self._shutdown:
            return
        self._shutdown = True
        try:
            await _resolve(self._worker.shutdown())
        finally:
            self._worker.stop()

    async def ensure_symbol(self, symbol: str) -> SymbolSpec:
        """Make ``symbol`` available in Market Watch, selecting it if hidden."""
        return await _resolve(self._worker.ensure_symbol(symbol))

    async def symbol_info(self, symbol: str) -> SymbolSpec:
        """Return contract metadata for ``symbol``."""
        return await _resolve(self._worker.symbol_info(symbol))

    async def account_info(self) -> AccountData:
        """Return the current account snapshot."""
        return await _resolve(self._worker.account_info())

    async def positions(self) -> list[PositionData]:
        """Return all open positions."""
        return await _resolve(self._worker.positions())

    async def deals_by_time(self, start_ms: int, end_ms: int) -> list[DealData]:
        """Return closed deals whose broker time falls within the window (ms)."""
        return await _resolve(self._worker.deals_by_time(start_ms, end_ms))

    async def rates_from_pos(self, timeframe: Timeframe, count: int, start: int = 0) -> list[Bar]:
        """Return ``count`` bars of ``timeframe`` ending ``start`` bars back."""
        return await _resolve(self._worker.rates_from_pos(timeframe, count, start))

    async def rates_in_range(
        self,
        timeframe: Timeframe,
        utc_from_s: int,
        utc_to_s: int,
        symbol: str | None = None,
    ) -> list[Bar]:
        """Return bars of ``timeframe`` within ``[utc_from_s, utc_to_s]``.

        Defaults to the first configured symbol (gold) when ``symbol`` is None.
        """
        resolved = symbol if symbol is not None else self._symbols[0]
        return await _resolve(
            self._worker.rates_in_range(resolved, timeframe, utc_from_s, utc_to_s)
        )

    async def last_error(self) -> tuple[int, str] | None:
        """Return the broker's last ``(code, message)`` pair, or None."""
        return await _resolve(self._worker.last_error())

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
        return await _resolve(self._worker.order_send_market(symbol, side, volume, sl, tp, comment))

    async def close_position(self, ticket: int) -> bool:
        """Market-close one position; False when the ticket is not open."""
        return await _resolve(self._worker.close_position(ticket))

    async def modify_position(self, ticket: int, sl: float, tp: float) -> bool:
        """Move SL/TP on one position; False when the ticket is not open."""
        return await _resolve(self._worker.modify_position(ticket, sl, tp))

    def drain_ticks(self) -> list[TickData]:
        """Return and clear every queued tick. Non-blocking."""
        return self._worker.drain_ticks()

    def health(self) -> Mt5Health:
        """Return the worker's current session state."""
        return self._worker.health()

    def clock_offset(self) -> ClockOffset | None:
        """Return the connect-time broker-clock check, or None when unmeasured."""
        return self._clock_offset

    def spec_for(self, symbol: str) -> SymbolSpec | None:
        """Return the cached metadata for ``symbol``, or None when not loaded."""
        if not self._registry.has(symbol):
            return None
        return self._registry.get_spec(symbol)


__all__ = ["Mt5Client"]
