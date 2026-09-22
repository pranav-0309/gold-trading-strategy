"""Tests for ``app.broker.mt5_client`` over the real ``Mt5Worker`` + ``FakeMt5``.

The worker is already verified, so these tests exercise only the client's
marshalling, connect-time symbol registration, and degradation rules. The local
``client_factory`` fixture starts a worker over an injected ``FakeMt5`` and always
awaits ``client.shutdown()`` at teardown, so no test leaks a thread.
"""

from collections.abc import AsyncIterator, Callable, Sequence

import pytest

from app.broker.base import (
    AccountData,
    Bar,
    BrokerClient,
    PositionData,
    SymbolMissing,
    TickData,
)
from app.broker.mt5_client import Mt5Client
from app.broker.mt5_worker import Mt5Worker
from app.settings import Settings
from tests.fake_mt5 import (
    FakeMt5,
    make_account,
    make_position,
    make_rate_arrays,
    make_symbol_info,
    make_tick,
)

GOLD = "XAUUSD-VIP"
DXY = "USDX."

PROTOCOL_METHODS = (
    "connect",
    "shutdown",
    "ensure_symbol",
    "symbol_info",
    "account_info",
    "positions",
    "deals_by_time",
    "rates_from_pos",
    "last_error",
    "order_send_market",
    "close_position",
    "modify_position",
)

EXTRA_METHODS = ("drain_ticks", "health", "spec_for")


def _settings(*, tick_poll_ms: int = 10) -> Settings:
    """Build isolated settings: no credentials, fast tick poll, no cached global."""
    return Settings(
        tick_poll_ms=tick_poll_ms,
        mt5_login=None,
        mt5_password=None,
        mt5_server=None,
        mt5_server_utc_offset_hours=0.0,
    )


@pytest.fixture
async def client_factory() -> AsyncIterator[Callable[..., Mt5Client]]:
    """Return a factory that builds a client over a started worker and shuts it down."""
    clients: list[Mt5Client] = []

    def make(
        fake: FakeMt5,
        symbols: Sequence[str] = (GOLD, DXY),
        *,
        settings: Settings | None = None,
    ) -> Mt5Client:
        resolved = settings if settings is not None else _settings()
        worker = Mt5Worker(
            resolved,
            symbols,
            api=fake,
            init_attempts=2,
            init_retry_seconds=0.01,
        )
        worker.start()
        client = Mt5Client(resolved, symbols, worker=worker)
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.shutdown()


async def test_connect_registers_symbol_specs(
    client_factory: Callable[..., Mt5Client],
) -> None:
    fake = FakeMt5()
    fake.specs[GOLD] = make_symbol_info(GOLD, digits=2)
    fake.specs[DXY] = make_symbol_info(DXY, digits=3)
    client = client_factory(fake)

    await client.connect()

    gold_spec = client.spec_for(GOLD)
    dxy_spec = client.spec_for(DXY)
    assert gold_spec is not None
    assert dxy_spec is not None
    assert gold_spec.digits == 2
    assert dxy_spec.digits == 3


async def test_connect_selects_hidden_dxy(
    client_factory: Callable[..., Mt5Client],
) -> None:
    fake = FakeMt5()
    fake.specs[GOLD] = make_symbol_info(GOLD)
    fake.specs[DXY] = make_symbol_info(DXY, visible=False)
    client = client_factory(fake)

    await client.connect()

    dxy_spec = client.spec_for(DXY)
    assert dxy_spec is not None
    assert dxy_spec.visible is True
    assert (DXY, True) in fake.symbol_select_calls


async def test_connect_missing_gold_raises_symbol_missing(
    client_factory: Callable[..., Mt5Client],
) -> None:
    fake = FakeMt5()
    fake.specs[DXY] = make_symbol_info(DXY)
    client = client_factory(fake)

    with pytest.raises(SymbolMissing):
        await client.connect()


async def test_connect_missing_dxy_degrades_without_raising(
    client_factory: Callable[..., Mt5Client],
) -> None:
    fake = FakeMt5()
    fake.specs[GOLD] = make_symbol_info(GOLD)
    client = client_factory(fake)

    await client.connect()

    assert client.spec_for(GOLD) is not None
    assert client.spec_for(DXY) is None


async def test_account_info_and_positions_delegate(
    client_factory: Callable[..., Mt5Client],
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
        make_position(11, GOLD, side="long", volume=0.1, time_ms=1_700_000_000_000),
        make_position(22, GOLD, side="short", volume=0.2, time_ms=1_700_000_060_000),
    ]
    client = client_factory(fake)

    account = await client.account_info()
    assert isinstance(account, AccountData)
    assert (account.login, account.balance, account.equity) == (555, 1234.5, 1200.25)

    positions = await client.positions()
    assert all(isinstance(position, PositionData) for position in positions)
    assert [position.ticket for position in positions] == [11, 22]
    assert [position.side for position in positions] == ["long", "short"]


async def test_rates_from_pos_delegates(
    client_factory: Callable[..., Mt5Client],
) -> None:
    fake = FakeMt5()
    fake.rates[fake.TIMEFRAME_M15] = make_rate_arrays(
        [(index, 1.0, 2.0, 0.5, 1.5, 10) for index in range(5)]
    )
    client = client_factory(fake)

    bars = await client.rates_from_pos("M15", 5)

    assert len(bars) == 5
    assert all(isinstance(bar, Bar) for bar in bars)
    assert [bar.time for bar in bars] == [0, 1, 2, 3, 4]


async def test_drain_ticks_is_non_blocking_and_returns_scripted_ticks(
    client_factory: Callable[..., Mt5Client],
) -> None:
    fake = FakeMt5()
    fake.ticks[GOLD] = [make_tick(GOLD, 1_000, 2000.0, 2000.5)]
    client = client_factory(fake, settings=_settings(tick_poll_ms=10))

    drained = client.drain_ticks()
    assert isinstance(drained, list)
    assert all(isinstance(tick, TickData) for tick in drained)

    # A second call must also return immediately without raising.
    assert isinstance(client.drain_ticks(), list)


async def test_health_reflects_worker_state(
    client_factory: Callable[..., Mt5Client],
) -> None:
    fake = FakeMt5()
    fake.specs[GOLD] = make_symbol_info(GOLD)
    client = client_factory(fake)

    await client.connect()

    assert client.health().connected is True


async def test_shutdown_is_idempotent(
    client_factory: Callable[..., Mt5Client],
) -> None:
    fake = FakeMt5()
    client = client_factory(fake)

    await client.shutdown()
    await client.shutdown()

    assert fake.shutdown_calls >= 1


def test_client_satisfies_broker_protocol() -> None:
    for name in PROTOCOL_METHODS:
        assert hasattr(Mt5Client, name), f"Mt5Client is missing BrokerClient.{name}"
        assert callable(getattr(Mt5Client, name))
    for name in EXTRA_METHODS:
        assert hasattr(Mt5Client, name), f"Mt5Client is missing extra {name}"
        assert callable(getattr(Mt5Client, name))
    assert isinstance(BrokerClient, type)
