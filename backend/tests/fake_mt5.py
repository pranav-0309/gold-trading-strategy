"""In-memory fake of the narrow ``MetaTrader5`` module surface used by ``Mt5Worker``.

The worker imports ``MetaTrader5`` at module scope, so unit tests swap this module
object in its place (``monkeypatch.setattr(worker, "mt5", FakeMt5())``). Nothing
here imports the real package: the fake is pure Python and deterministic.

Scripting model
---------------
Build a ``FakeMt5``, then mutate its public attributes to describe the scenario:

* ``specs``, ``open_positions``, ``deals``, ``rates`` and ``ticks`` hold the data
  the worker reads. Build them with the ``make_*`` helpers so every attribute name
  matches what the real terminal returns.
* ``init_results`` scripts ``initialize()``: a list of bools consumed in order,
  then always True. ``login_ok`` scripts ``login()``.
* ``tick_mode`` scripts ``symbol_info_tick()``: ``"ok"`` pops the next queued tick,
  ``"none"`` returns None (market closed), ``"raise"`` raises ``RuntimeError``,
  ``"stuck"`` keeps returning the same tick so ``time_msc`` dedupe is testable, and
  ``"advancing"`` returns a live stamp shifted by ``tick_clock_offset_s`` (a feed
  whose quote moves, for clock-skew liveness).
* ``rates_none`` makes ``copy_rates_from_pos()`` return None.
* ``order_result`` is returned verbatim by ``order_send()``.

Every call is recorded (``init_calls``, ``initialize_kwargs``, ``login_calls``,
``shutdown_calls``, ``symbol_select_calls``, ``sent_requests``) so tests can assert
on the worker's side effects.
"""

import time
from datetime import datetime
from types import SimpleNamespace
from typing import Any

TIMEFRAME_M1 = 1
TIMEFRAME_M5 = 5
TIMEFRAME_M15 = 15
TIMEFRAME_H1 = 16385
TIMEFRAME_H4 = 16388

POSITION_TYPE_BUY = 0
POSITION_TYPE_SELL = 1

TRADE_RETCODE_DONE = 10009
TRADE_ACTION_DEAL = 1
TRADE_ACTION_SLTP = 6

ORDER_TYPE_BUY = 0
ORDER_TYPE_SELL = 1
ORDER_FILLING_IOC = 1
ORDER_TIME_GTC = 0


def make_symbol_info(
    symbol: str,
    digits: int = 2,
    point: float = 0.01,
    contract_size: float = 100.0,
    tick_value: float = 1.0,
    volume_min: float = 0.01,
    volume_step: float = 0.01,
    visible: bool = True,
) -> SimpleNamespace:
    """Build a ``symbol_info()`` stub with gold-like defaults."""
    return SimpleNamespace(
        name=symbol,
        digits=digits,
        point=point,
        trade_contract_size=contract_size,
        trade_tick_value=tick_value,
        volume_min=volume_min,
        volume_step=volume_step,
        visible=visible,
    )


def make_tick(symbol: str, time_msc: int, bid: float, ask: float) -> SimpleNamespace:
    """Build a ``symbol_info_tick()`` stub; ``time`` is the second-resolution stamp."""
    return SimpleNamespace(time=time_msc // 1000, time_msc=time_msc, bid=bid, ask=ask)


def make_account(
    login: int = 1147396,
    balance: float = 100_000.0,
    equity: float = 100_000.0,
    margin: float = 0.0,
    currency: str = "USD",
    server: str = "VTMarkets-Demo",
) -> SimpleNamespace:
    """Build an ``account_info()`` stub."""
    return SimpleNamespace(
        login=login,
        balance=balance,
        equity=equity,
        margin=margin,
        currency=currency,
        server=server,
    )


def make_position(
    ticket: int,
    symbol: str,
    side: str = "long",
    volume: float = 0.1,
    price_open: float = 2000.0,
    sl: float = 1990.0,
    tp: float = 2020.0,
    time_ms: int = 0,
    profit: float = 0.0,
    swap: float = 0.0,
) -> SimpleNamespace:
    """Build a ``positions_get()`` stub; ``type`` follows the MT5 position constants."""
    return SimpleNamespace(
        ticket=ticket,
        symbol=symbol,
        type=POSITION_TYPE_BUY if side == "long" else POSITION_TYPE_SELL,
        volume=volume,
        price_open=price_open,
        sl=sl,
        tp=tp,
        time=time_ms // 1000,
        time_msc=time_ms,
        profit=profit,
        swap=swap,
    )


def make_deal(
    ticket: int,
    position_id: int,
    symbol: str,
    side: str = "long",
    volume: float = 0.1,
    price: float = 2000.0,
    profit: float = 0.0,
    time_ms: int = 0,
) -> SimpleNamespace:
    """Build a ``history_deals_get()`` stub; ``time`` is epoch seconds."""
    return SimpleNamespace(
        ticket=ticket,
        position_id=position_id,
        symbol=symbol,
        type=POSITION_TYPE_BUY if side == "long" else POSITION_TYPE_SELL,
        volume=volume,
        price=price,
        profit=profit,
        time=time_ms // 1000,
        time_msc=time_ms,
    )


class _RateArrays(SimpleNamespace):
    """Parallel OHLCV lists shaped like MT5's structured rate array.

    Supports ``len()``, field access by name (``rates["time"]``) and slice
    indexing, so ``copy_rates_from_pos`` can return a shorter-than-requested
    window to signal history exhaustion.
    """

    def __len__(self) -> int:
        return len(self.time)

    def __getitem__(self, key: str | slice) -> Any:
        if isinstance(key, str):
            return getattr(self, key)
        return _RateArrays(
            time=self.time[key],
            open=self.open[key],
            high=self.high[key],
            low=self.low[key],
            close=self.close[key],
            tick_volume=self.tick_volume[key],
        )


def make_rate_arrays(bars: list[tuple[int, float, float, float, float, int]]) -> _RateArrays:
    """Build a ``copy_rates_from_pos()`` result from ``(time, o, h, l, c, volume)`` tuples."""
    return _RateArrays(
        time=[bar[0] for bar in bars],
        open=[bar[1] for bar in bars],
        high=[bar[2] for bar in bars],
        low=[bar[3] for bar in bars],
        close=[bar[4] for bar in bars],
        tick_volume=[bar[5] for bar in bars],
    )


def make_order_result(
    retcode: int = TRADE_RETCODE_DONE, comment: str = "", order: int = 12345
) -> SimpleNamespace:
    """Build an ``order_send()`` result stub."""
    return SimpleNamespace(retcode=retcode, comment=comment, order=order)


def _epoch_seconds(value: Any) -> float:
    """Normalize a datetime or numeric window bound to epoch seconds."""
    if isinstance(value, datetime):
        return value.timestamp()
    return float(value)


class FakeMt5:
    """Scriptable stand-in for the MetaTrader5 module surface used by Mt5Worker."""

    TIMEFRAME_M1 = TIMEFRAME_M1
    TIMEFRAME_M5 = TIMEFRAME_M5
    TIMEFRAME_M15 = TIMEFRAME_M15
    TIMEFRAME_H1 = TIMEFRAME_H1
    TIMEFRAME_H4 = TIMEFRAME_H4
    POSITION_TYPE_BUY = POSITION_TYPE_BUY
    POSITION_TYPE_SELL = POSITION_TYPE_SELL
    TRADE_RETCODE_DONE = TRADE_RETCODE_DONE
    TRADE_ACTION_DEAL = TRADE_ACTION_DEAL
    TRADE_ACTION_SLTP = TRADE_ACTION_SLTP
    ORDER_TYPE_BUY = ORDER_TYPE_BUY
    ORDER_TYPE_SELL = ORDER_TYPE_SELL
    ORDER_FILLING_IOC = ORDER_FILLING_IOC
    ORDER_TIME_GTC = ORDER_TIME_GTC

    def __init__(self, init_results: list[bool] | None = None, login_ok: bool = True) -> None:
        self.init_results: list[bool] = list(init_results) if init_results is not None else []
        self.login_ok = login_ok
        self.init_calls = 0
        self.initialize_kwargs: list[dict[str, Any]] = []
        self.login_calls: list[tuple[int, str, str]] = []
        self.shutdown_calls = 0
        self.symbol_select_calls: list[tuple[str, bool]] = []
        self.last_error_value: tuple[int, str] = (0, "no error")
        self.account: SimpleNamespace = make_account()
        self.specs: dict[str, SimpleNamespace] = {}
        self.open_positions: list[SimpleNamespace] = []
        self.deals: list[SimpleNamespace] = []
        self.rates: dict[int, _RateArrays] = {}
        self.ticks: dict[str, list[SimpleNamespace]] = {}
        self.order_result: SimpleNamespace = make_order_result()
        self.sent_requests: list[dict[str, Any]] = []
        self.tick_mode = "ok"
        self.tick_clock_offset_s = 0.0
        self.rates_none = False
        self.rates_range_none = False

    def initialize(self, **kwargs: Any) -> bool:
        """Consume the next scripted init result (default True) and record the call."""
        self.init_calls += 1
        self.initialize_kwargs.append(dict(kwargs))
        if self.init_results:
            return self.init_results.pop(0)
        return True

    def login(self, login: int, password: str, server: str) -> bool:
        """Record the credentials and return the scripted ``login_ok``."""
        self.login_calls.append((login, password, server))
        return self.login_ok

    def shutdown(self) -> None:
        """Record a shutdown call."""
        self.shutdown_calls += 1

    def last_error(self) -> tuple[int, str]:
        """Return the scripted ``(code, message)`` pair."""
        return self.last_error_value

    def symbol_info(self, symbol: str) -> SimpleNamespace | None:
        """Return the registered spec, or None when the broker does not offer it."""
        return self.specs.get(symbol)

    def symbol_select(self, symbol: str, enable: bool) -> bool:
        """Record the call and flip ``visible`` when the symbol is registered."""
        self.symbol_select_calls.append((symbol, enable))
        spec = self.specs.get(symbol)
        if spec is None:
            return False
        spec.visible = enable
        return True

    def symbol_info_tick(self, symbol: str) -> SimpleNamespace | None:
        """Return the next queued tick, honouring ``tick_mode``."""
        if self.tick_mode == "raise":
            raise RuntimeError("tick failure")
        if self.tick_mode == "none":
            return None
        if self.tick_mode == "advancing":
            stamp_ms = int((time.time() + self.tick_clock_offset_s) * 1000)
            return make_tick(symbol, stamp_ms, 2000.0, 2000.5)
        ticks = self.ticks.get(symbol)
        if not ticks:
            return None
        if self.tick_mode == "stuck":
            return ticks[0]
        return ticks.pop(0)

    def account_info(self) -> SimpleNamespace:
        """Return the scripted account snapshot."""
        return self.account

    def positions_get(self) -> list[SimpleNamespace]:
        """Return a copy of the open positions."""
        return list(self.open_positions)

    def history_deals_get(self, dt_from: Any, dt_to: Any) -> list[SimpleNamespace]:
        """Return deals whose ``time`` (epoch seconds) falls in the window."""
        start = _epoch_seconds(dt_from)
        end = _epoch_seconds(dt_to)
        return [deal for deal in self.deals if start <= deal.time <= end]

    def copy_rates_from_pos(
        self, symbol: str, timeframe: int, start_pos: int, count: int
    ) -> _RateArrays | None:
        """Return up to ``count`` bars ending ``start_pos`` bars back from the newest."""
        if self.rates_none:
            return None
        rates = self.rates.get(timeframe)
        if rates is None:
            return make_rate_arrays([])
        end = len(rates) - start_pos
        if end <= 0:
            return make_rate_arrays([])
        begin = max(0, end - count)
        return rates[begin:end]

    def copy_rates_range(
        self, symbol: str, timeframe: int, date_from: Any, date_to: Any
    ) -> _RateArrays | None:
        """Return bars whose ``time`` falls within ``[date_from, date_to]``."""
        if self.rates_none or self.rates_range_none:
            return None
        rates = self.rates.get(timeframe)
        if rates is None:
            return make_rate_arrays([])
        start = _epoch_seconds(date_from)
        end = _epoch_seconds(date_to)
        indices = [index for index, stamp in enumerate(rates.time) if start <= stamp <= end]
        if not indices:
            return make_rate_arrays([])
        return rates[indices[0] : indices[-1] + 1]

    def order_send(self, request: dict[str, Any]) -> SimpleNamespace:
        """Record the request and return the scripted order result."""
        self.sent_requests.append(request)
        return self.order_result


__all__ = [
    "ORDER_FILLING_IOC",
    "ORDER_TIME_GTC",
    "ORDER_TYPE_BUY",
    "ORDER_TYPE_SELL",
    "POSITION_TYPE_BUY",
    "POSITION_TYPE_SELL",
    "TIMEFRAME_H1",
    "TIMEFRAME_H4",
    "TIMEFRAME_M1",
    "TIMEFRAME_M15",
    "TIMEFRAME_M5",
    "TRADE_ACTION_DEAL",
    "TRADE_RETCODE_DONE",
    "FakeMt5",
    "make_account",
    "make_deal",
    "make_order_result",
    "make_position",
    "make_rate_arrays",
    "make_symbol_info",
    "make_tick",
]
