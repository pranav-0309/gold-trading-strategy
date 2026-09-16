"""Tests for ``app.broker.mt5_worker`` driven by the scriptable ``FakeMt5``.

No test imports MetaTrader5: every worker is constructed with an injected
``FakeMt5`` and a tiny ``init_retry_seconds`` so the retry loops stay fast. The
local ``worker_factory`` fixture starts each worker and stops it at teardown, so
no test leaks a thread.
"""

import time
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import pytest

from app.broker.base import (
    AccountData,
    BrokerAuthError,
    BrokerUnavailable,
    OrderRejected,
    PositionData,
    SymbolMissing,
    SymbolNotSelected,
    SymbolSpec,
    TickData,
    TransientIpcError,
)
from app.broker.mt5_worker import MAX_BARS_CHUNK, Mt5Worker
from app.settings import Settings
from tests.fake_mt5 import (
    ORDER_TYPE_BUY,
    FakeMt5,
    make_account,
    make_order_result,
    make_position,
    make_rate_arrays,
    make_symbol_info,
    make_tick,
)

GOLD = "XAUUSD-VIP"
HIDDEN = "USDX."


def _settings(
    *,
    tick_poll_ms: int = 10,
    mt5_login: int | None = None,
    mt5_password: str | None = None,
    mt5_server: str | None = None,
) -> Settings:
    """Build isolated settings: no credentials, fast tick poll, no cached global."""
    return Settings(
        tick_poll_ms=tick_poll_ms,
        mt5_login=mt5_login,
        mt5_password=mt5_password,
        mt5_server=mt5_server,
    )


@pytest.fixture
def worker_factory() -> Iterator[Callable[..., Mt5Worker]]:
    """Return a factory that starts a worker and stops every one at teardown."""
    started: list[Mt5Worker] = []

    def make(
        fake: FakeMt5,
        symbols: Sequence[str] = (GOLD,),
        *,
        settings: Settings | None = None,
        init_attempts: int = 5,
    ) -> Mt5Worker:
        worker = Mt5Worker(
            settings if settings is not None else _settings(),
            symbols,
            api=fake,
            init_attempts=init_attempts,
            init_retry_seconds=0.01,
        )
        worker.start()
        started.append(worker)
        return worker

    yield make
    for worker in started:
        worker.stop()


def _wait_for_ticks(worker: Mt5Worker, count: int, timeout: float = 2.0) -> list[TickData]:
    """Drain ticks until ``count`` have arrived or ``timeout`` elapses."""
    deadline = time.monotonic() + timeout
    collected: list[TickData] = []
    while len(collected) < count and time.monotonic() < deadline:
        collected.extend(worker.drain_ticks())
        if len(collected) < count:
            time.sleep(0.01)
    return collected


def test_connect_exhausts_attempts_raises_broker_unavailable(
    worker_factory: Callable[..., Mt5Worker],
) -> None:
    fake = FakeMt5(init_results=[False, False])
    worker = worker_factory(fake, init_attempts=2)
    with pytest.raises(BrokerUnavailable):
        worker.connect().result()
    assert fake.init_calls == 2


def test_connect_retries_then_succeeds(worker_factory: Callable[..., Mt5Worker]) -> None:
    fake = FakeMt5(init_results=[False, True])
    worker = worker_factory(fake, init_attempts=3)
    worker.connect().result()
    assert worker.health().connected is True
    assert fake.init_calls == 2


def test_connect_login_rejected_raises_auth_error(
    worker_factory: Callable[..., Mt5Worker],
) -> None:
    fake = FakeMt5(login_ok=False)
    settings = _settings(mt5_login=1147396, mt5_password="secret", mt5_server="VTMarkets-Demo")
    worker = worker_factory(fake, settings=settings)
    with pytest.raises(BrokerAuthError):
        worker.connect().result()
    assert fake.login_calls == [(1147396, "secret", "VTMarkets-Demo")]


def test_login_skipped_when_credentials_absent(worker_factory: Callable[..., Mt5Worker]) -> None:
    fake = FakeMt5()
    worker = worker_factory(fake)
    worker.connect().result()
    assert fake.login_calls == []


def test_account_and_positions_convert_to_domain_types(
    worker_factory: Callable[..., Mt5Worker],
) -> None:
    fake = FakeMt5()
    fake.account = make_account(
        login=555,
        balance=1234.5,
        equity=1200.25,
        margin=10.0,
        currency="USD",
        server="Srv",
    )
    fake.open_positions = [
        make_position(
            11,
            GOLD,
            side="long",
            volume=0.1,
            price_open=2000.0,
            sl=1990.0,
            tp=2020.0,
            time_ms=1_700_000_000_000,
            profit=5.5,
            swap=-0.25,
        ),
        make_position(
            22,
            GOLD,
            side="short",
            volume=0.2,
            price_open=2010.0,
            sl=2020.0,
            tp=1990.0,
            time_ms=1_700_000_060_000,
            profit=-3.0,
            swap=0.0,
        ),
    ]
    worker = worker_factory(fake)

    account = worker.account_info().result()
    assert isinstance(account, AccountData)
    assert (account.login, account.balance, account.equity) == (555, 1234.5, 1200.25)
    assert (account.margin, account.currency, account.server) == (10.0, "USD", "Srv")

    positions = worker.positions().result()
    assert isinstance(positions[0], PositionData)
    assert [position.side for position in positions] == ["long", "short"]
    assert [position.ticket for position in positions] == [11, 22]
    assert positions[0].time_ms == 1_700_000_000_000
    assert positions[1].volume == 0.2


def test_symbol_missing_raises(worker_factory: Callable[..., Mt5Worker]) -> None:
    worker = worker_factory(FakeMt5())
    with pytest.raises(SymbolMissing):
        worker.ensure_symbol("NOPE").result()


def test_hidden_symbol_selects_then_returns(worker_factory: Callable[..., Mt5Worker]) -> None:
    fake = FakeMt5()
    fake.specs[HIDDEN] = make_symbol_info(HIDDEN, visible=False)
    worker = worker_factory(fake)

    spec = worker.ensure_symbol(HIDDEN).result()
    assert isinstance(spec, SymbolSpec)
    assert spec.symbol == HIDDEN
    assert spec.visible is True
    assert fake.symbol_select_calls == [(HIDDEN, True)]


def test_symbol_info_on_hidden_raises_not_selected(
    worker_factory: Callable[..., Mt5Worker],
) -> None:
    fake = FakeMt5()
    fake.specs[HIDDEN] = make_symbol_info(HIDDEN, visible=False)
    worker = worker_factory(fake)
    with pytest.raises(SymbolNotSelected):
        worker.symbol_info(HIDDEN).result()


def test_copy_rates_none_maps_last_error(worker_factory: Callable[..., Mt5Worker]) -> None:
    fake = FakeMt5()
    fake.rates_none = True
    fake.last_error_value = (-10005, "IPC timeout")
    worker = worker_factory(fake)
    with pytest.raises(TransientIpcError):
        worker.rates_from_pos("M15", 10).result()


def test_copy_rates_empty_returns_empty_list(worker_factory: Callable[..., Mt5Worker]) -> None:
    worker = worker_factory(FakeMt5())
    assert worker.rates_from_pos("M15", 10).result() == []


def test_chunked_rates_pages_with_advancing_start_pos(
    worker_factory: Callable[..., Mt5Worker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeMt5()
    total = MAX_BARS_CHUNK + 1
    fake.rates[fake.TIMEFRAME_M15] = make_rate_arrays(
        [(index, 1.0, 1.0, 1.0, 1.0, 1) for index in range(total)]
    )
    calls: list[tuple[int, int]] = []
    original = fake.copy_rates_from_pos

    def counting(symbol: str, timeframe: int, start_pos: int, count: int) -> Any:
        calls.append((start_pos, count))
        return original(symbol, timeframe, start_pos, count)

    monkeypatch.setattr(fake, "copy_rates_from_pos", counting)
    worker = worker_factory(fake)

    bars = worker.rates_from_pos("M15", total).result()
    assert len(bars) == total
    assert [bar.time for bar in bars] == list(range(total))
    assert len(calls) > 1
    assert calls[0] == (0, MAX_BARS_CHUNK)
    assert calls[1][0] == MAX_BARS_CHUNK


def test_tick_poll_emits_and_dedupes_on_time_msc(
    worker_factory: Callable[..., Mt5Worker],
) -> None:
    fake = FakeMt5()
    fake.ticks[GOLD] = [
        make_tick(GOLD, 1_000, 2000.0, 2000.5),
        make_tick(GOLD, 2_000, 2001.0, 2001.5),
    ]
    worker = worker_factory(fake)

    ticks = _wait_for_ticks(worker, 2)
    assert [tick.epoch_ms for tick in ticks] == [1_000, 2_000]
    assert ticks[0].symbol == GOLD
    assert (ticks[0].bid, ticks[0].ask) == (2000.0, 2000.5)

    time.sleep(0.05)
    assert worker.drain_ticks() == []

    fake.ticks[GOLD] = [make_tick(GOLD, 3_000, 2002.0, 2002.5)]
    fake.tick_mode = "stuck"
    stuck = _wait_for_ticks(worker, 1)
    assert [tick.epoch_ms for tick in stuck] == [3_000]

    time.sleep(0.05)
    assert worker.drain_ticks() == []


def test_tick_poll_market_closed_emits_nothing(worker_factory: Callable[..., Mt5Worker]) -> None:
    fake = FakeMt5()
    fake.tick_mode = "none"
    worker = worker_factory(fake)
    time.sleep(0.05)
    assert worker.drain_ticks() == []


def test_tick_poll_recovers_after_transient_failure(
    worker_factory: Callable[..., Mt5Worker],
) -> None:
    fake = FakeMt5()
    fake.tick_mode = "raise"
    worker = worker_factory(fake)
    time.sleep(0.05)

    fake.tick_mode = "ok"
    fake.ticks[GOLD] = [make_tick(GOLD, 5_000, 2003.0, 2003.5)]
    ticks = _wait_for_ticks(worker, 1, timeout=3.0)
    assert [tick.epoch_ms for tick in ticks] == [5_000]


def test_order_send_market_rejected_raises(worker_factory: Callable[..., Mt5Worker]) -> None:
    fake = FakeMt5()
    fake.order_result = make_order_result(retcode=10016, comment="invalid stops")
    worker = worker_factory(fake)
    with pytest.raises(OrderRejected) as excinfo:
        worker.order_send_market(GOLD, "long", 0.1, 1990.0, 2020.0).result()
    assert excinfo.value.retcode == 10016


def test_order_send_market_success_returns_ticket(
    worker_factory: Callable[..., Mt5Worker],
) -> None:
    fake = FakeMt5()
    fake.order_result = make_order_result(order=4242)
    worker = worker_factory(fake)

    ticket = worker.order_send_market(GOLD, "long", 0.1, 1990.0, 2020.0).result()
    assert ticket == 4242
    assert fake.sent_requests[0]["symbol"] == GOLD
    assert fake.sent_requests[0]["type"] == ORDER_TYPE_BUY


def test_close_position_unknown_ticket_returns_false(
    worker_factory: Callable[..., Mt5Worker],
) -> None:
    fake = FakeMt5()
    worker = worker_factory(fake)
    assert worker.close_position(999).result() is False

    fake.open_positions = [make_position(999, GOLD, side="long")]
    assert worker.close_position(999).result() is True
    assert fake.sent_requests[-1]["position"] == 999


def test_stop_is_idempotent_and_joins(worker_factory: Callable[..., Mt5Worker]) -> None:
    fake = FakeMt5()
    worker = worker_factory(fake)
    worker.stop()
    worker.stop()
    assert fake.shutdown_calls >= 1


def test_health_reflects_connection_state(worker_factory: Callable[..., Mt5Worker]) -> None:
    worker = worker_factory(FakeMt5())
    assert worker.health().connected is False
    worker.connect().result()
    assert worker.health().connected is True
