"""Tests for ``BrokerClient.modify_position`` (Phase 5 step 1).

Covers the FakeBroker happy path, the non-open-ticket False contract, the
worker-level retcode mapping (rejection raises ``OrderRejected``), the SL/TP
modify request shape, and client delegation. No test touches live MT5, the
network, or real LLM keys: the worker tests drive ``FakeMt5`` and the client
tests drive a worker over ``FakeMt5``.
"""

from collections.abc import AsyncIterator, Callable, Iterator, Sequence

import pytest

from app.broker.base import BrokerClient, BrokerUnavailable, OrderRejected, map_mt5_error
from app.broker.fake import FakeBroker
from app.broker.mt5_client import Mt5Client
from app.broker.mt5_worker import Mt5Worker
from app.settings import Settings
from tests.fake_mt5 import (
    TRADE_ACTION_SLTP,
    FakeMt5,
    make_order_result,
    make_position,
    make_symbol_info,
)

GOLD = "XAUUSD-VIP"


def _settings() -> Settings:
    """Build isolated settings: no credentials, fast tick poll, no cached global."""
    return Settings(
        tick_poll_ms=10,
        mt5_login=None,
        mt5_password=None,
        mt5_server=None,
    )


@pytest.fixture
def worker_factory() -> Iterator[Callable[..., Mt5Worker]]:
    """Return a factory that starts a worker and stops every one at teardown."""
    started: list[Mt5Worker] = []

    def make(fake: FakeMt5, symbols: Sequence[str] = (GOLD,)) -> Mt5Worker:
        worker = Mt5Worker(
            _settings(),
            symbols,
            api=fake,
            init_attempts=2,
            init_retry_seconds=0.01,
        )
        worker.start()
        started.append(worker)
        return worker

    yield make
    for worker in started:
        worker.stop()


@pytest.fixture
async def client_factory() -> AsyncIterator[Callable[..., Mt5Client]]:
    """Return a factory that builds a client over a started worker and shuts it down."""
    clients: list[Mt5Client] = []

    def make(fake: FakeMt5, symbols: Sequence[str] = (GOLD,)) -> Mt5Client:
        worker = Mt5Worker(
            _settings(),
            symbols,
            api=fake,
            init_attempts=2,
            init_retry_seconds=0.01,
        )
        worker.start()
        client = Mt5Client(_settings(), symbols, worker=worker)
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.shutdown()


def test_modify_position_is_on_the_protocol() -> None:
    assert "modify_position" in BrokerClient.__protocol_attrs__  # type: ignore[attr-defined]


async def test_fake_modify_happy_path_updates_sl_tp() -> None:
    broker = FakeBroker()
    broker.order_rejection = None
    ticket = await broker.order_send_market(GOLD, "long", 0.1, 1990.0, 2020.0)

    assert await broker.modify_position(ticket, 1995.0, 2025.0) is True

    assert broker.open_positions[0].sl == 1995.0
    assert broker.open_positions[0].tp == 2025.0
    assert broker.modifies == [(ticket, 1995.0, 2025.0)]


async def test_fake_modify_returns_false_for_non_open_ticket() -> None:
    broker = FakeBroker()
    assert await broker.modify_position(1234, 1995.0, 2025.0) is False

    broker.order_rejection = None
    ticket = await broker.order_send_market(GOLD, "long", 0.1, 1990.0, 2020.0)
    assert await broker.close_position(ticket) is True
    assert await broker.modify_position(ticket, 1995.0, 2025.0) is False
    assert broker.modifies == []


async def test_fake_modify_while_disconnected_raises() -> None:
    broker = FakeBroker()
    await broker.shutdown()
    with pytest.raises(BrokerUnavailable):
        await broker.modify_position(1, 2.0, 3.0)


def test_worker_modify_unknown_ticket_returns_false(
    worker_factory: Callable[..., Mt5Worker],
) -> None:
    worker = worker_factory(FakeMt5())
    assert worker.modify_position(999, 1995.0, 2025.0).result() is False


def test_worker_modify_sends_sltp_request(
    worker_factory: Callable[..., Mt5Worker],
) -> None:
    fake = FakeMt5()
    fake.open_positions = [make_position(77, GOLD, side="long")]
    worker = worker_factory(fake)

    assert worker.modify_position(77, 1995.0, 2025.0).result() is True

    request = fake.sent_requests[-1]
    assert request["action"] == TRADE_ACTION_SLTP
    assert request["position"] == 77
    assert request["symbol"] == GOLD
    assert request["sl"] == 1995.0
    assert request["tp"] == 2025.0


def test_worker_modify_retcode_mapping_raises_order_rejected(
    worker_factory: Callable[..., Mt5Worker],
) -> None:
    fake = FakeMt5()
    fake.open_positions = [make_position(77, GOLD, side="long")]
    fake.order_result = make_order_result(retcode=10016, comment="invalid stops")
    worker = worker_factory(fake)

    with pytest.raises(OrderRejected) as excinfo:
        worker.modify_position(77, 1995.0, 2025.0).result()
    assert excinfo.value.retcode == 10016
    assert "modify_position 77" in str(excinfo.value)


def test_modify_retcode_taxonomy_mapping() -> None:
    assert isinstance(map_mt5_error(10016, "invalid stops"), OrderRejected)


async def test_client_modify_delegates_to_worker(
    client_factory: Callable[..., Mt5Client],
) -> None:
    fake = FakeMt5()
    fake.specs[GOLD] = make_symbol_info(GOLD)
    fake.open_positions = [make_position(77, GOLD, side="long")]
    client = client_factory(fake)
    await client.connect()

    assert await client.modify_position(77, 1995.0, 2025.0) is True
    assert await client.modify_position(999, 1995.0, 2025.0) is False
