"""Tests for the broker error taxonomy, symbol registry, and the FakeBroker."""

from typing import get_args

import pytest

from app.broker.base import (
    Bar,
    BrokerAuthError,
    BrokerClient,
    BrokerError,
    BrokerUnavailable,
    DealData,
    MarketClosed,
    OrderRejected,
    SymbolMissing,
    SymbolNotSelected,
    SymbolSpec,
    TickData,
    TransientIpcError,
    map_mt5_error,
)
from app.broker.fake import FakeBroker, make_spec
from app.broker.symbols import SymbolMap, SymbolRegistry
from app.settings import Settings
from app.timeframes import Timeframe

GOLD = "XAUUSD-VIP"
DXY = "USDX."


def test_fake_broker_satisfies_protocol() -> None:
    broker: BrokerClient = FakeBroker()
    assert isinstance(broker, FakeBroker)


def test_broker_client_surface_is_frozen() -> None:
    """Pin the protocol method set: later waves code against exactly this surface."""
    assert {name for name in BrokerClient.__protocol_attrs__} == {  # type: ignore[attr-defined]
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
    }


def test_error_hierarchy_and_retry_flags() -> None:
    for error_type in (
        BrokerUnavailable,
        BrokerAuthError,
        SymbolMissing,
        SymbolNotSelected,
        MarketClosed,
        OrderRejected,
        TransientIpcError,
    ):
        assert issubclass(error_type, BrokerError)
    assert TransientIpcError.retryable is True
    assert BrokerUnavailable.retryable is True
    assert SymbolMissing.retryable is False
    assert MarketClosed.retryable is False


def test_order_rejected_carries_retcode_and_comment() -> None:
    error = OrderRejected(10009, "Request rejected", context="entry")
    assert error.retcode == 10009
    assert error.comment == "Request rejected"
    assert "10009" in str(error)
    assert "Request rejected" in str(error)
    assert "entry" in str(error)


@pytest.mark.parametrize(
    ("code", "message", "expected"),
    [
        (-10005, "IPC timeout", TransientIpcError),
        (-10004, "IPC send failed", TransientIpcError),
        (-10001, "Failed to initialize", BrokerUnavailable),
        (4301, "Unknown symbol", SymbolMissing),
        (4302, "Symbol not selected", SymbolNotSelected),
        (10018, "Market closed", MarketClosed),
        (10021, "No quotes to process request", MarketClosed),
        (10009, "Request rejected", OrderRejected),
        (99999, "Something entirely new", BrokerUnavailable),
    ],
)
def test_map_mt5_error_classifies_codes(
    code: int, message: str, expected: type[BrokerError]
) -> None:
    assert isinstance(map_mt5_error(code, message), expected)


def test_map_mt5_error_uses_message_keywords_when_code_is_unhelpful() -> None:
    assert isinstance(map_mt5_error(-1, "IPC timeout while sending"), TransientIpcError)
    assert isinstance(map_mt5_error(-1, "unknown symbol 'XAUUSD'"), SymbolMissing)
    assert isinstance(map_mt5_error(-1, "market closed"), MarketClosed)
    assert isinstance(map_mt5_error(-1, "not initialized"), BrokerUnavailable)


def test_map_mt5_error_never_raises_and_always_falls_back() -> None:
    error = map_mt5_error(-424242, "")
    assert isinstance(error, BrokerUnavailable)
    assert error.retryable is True


async def test_transient_ipc_error_is_reproducible_from_the_fake() -> None:
    broker = FakeBroker()
    broker.fail_with["positions"] = TransientIpcError("IPC timeout")
    with pytest.raises(TransientIpcError):
        await broker.positions()
    assert await broker.account_info() is broker.account


async def test_fake_broker_disconnect_is_broker_unavailable() -> None:
    broker = FakeBroker()
    await broker.shutdown()
    assert broker.connected is False
    with pytest.raises(BrokerUnavailable):
        await broker.positions()
    await broker.connect()
    assert await broker.positions() == []


async def test_symbol_missing_for_unknown_symbol() -> None:
    broker = FakeBroker()
    with pytest.raises(SymbolMissing):
        await broker.symbol_info("NOPE")
    with pytest.raises(SymbolMissing):
        await broker.ensure_symbol("NOPE")


async def test_hidden_symbol_requires_ensure_symbol() -> None:
    broker = FakeBroker()
    broker.hidden(DXY)
    with pytest.raises(SymbolNotSelected):
        await broker.symbol_info(DXY)
    spec = await broker.ensure_symbol(DXY)
    assert spec.visible is True
    assert (await broker.symbol_info(DXY)).visible is True


async def test_market_closed_returns_empty_not_an_error() -> None:
    broker = FakeBroker()
    broker.specs[GOLD] = make_spec(GOLD)
    assert await broker.rates_from_pos("M5", 100) == []
    assert await broker.deals_by_time(0, 1) == []


async def test_rates_from_pos_honours_count_and_start() -> None:
    broker = FakeBroker()
    broker.rates["M5"] = [
        Bar(time=index * 300, open=1.0, high=1.0, low=1.0, close=1.0, volume=1)
        for index in range(10)
    ]
    latest = await broker.rates_from_pos("M5", 3)
    assert [bar.time for bar in latest] == [2100, 2400, 2700]
    earlier = await broker.rates_from_pos("M5", 3, start=5)
    assert [bar.time for bar in earlier] == [600, 900, 1200]
    assert await broker.rates_from_pos("M5", 3, start=50) == []


async def test_order_send_market_raises_order_rejected() -> None:
    broker = FakeBroker()
    with pytest.raises(OrderRejected) as excinfo:
        await broker.order_send_market(GOLD, "long", 0.1, 1900.0, 2000.0)
    assert excinfo.value.retcode == 10009
    assert broker.orders_sent == [(GOLD, "long", 0.1, 1900.0, 2000.0, "")]


async def test_order_send_market_succeeds_when_rejection_disabled() -> None:
    broker = FakeBroker()
    broker.order_rejection = None
    ticket = await broker.order_send_market(GOLD, "short", 0.2, 2000.0, 1900.0, "test")
    assert ticket == 1000
    assert len(broker.open_positions) == 1


async def test_close_position_false_for_unknown_ticket() -> None:
    broker = FakeBroker()
    assert await broker.close_position(1234) is False
    broker.order_rejection = None
    ticket = await broker.order_send_market(GOLD, "long", 0.1, 1.0, 2.0)
    assert await broker.close_position(ticket) is True
    assert await broker.close_position(ticket) is False
    assert broker.closed_tickets == [ticket]


async def test_fake_broker_can_queue_and_drain_ticks() -> None:
    broker = FakeBroker()
    tick = TickData(symbol=GOLD, epoch_ms=1, bid=1.0, ask=1.1)
    broker.push_tick(tick)
    assert broker.drain_ticks() == [tick]
    assert broker.drain_ticks() == []


async def test_deals_by_time_filters_the_window() -> None:
    broker = FakeBroker()
    broker.deals = [
        make_deal(ticket=1, time_ms=1000),
        make_deal(ticket=2, time_ms=5000),
    ]
    assert [deal.ticket for deal in await broker.deals_by_time(0, 2000)] == [1]
    assert [deal.ticket for deal in await broker.deals_by_time(0, 9000)] == [1, 2]


def test_symbol_map_reads_settings_not_hardcoded_names() -> None:
    settings = Settings(
        _env_file=None,
        mt5_symbol_gold="GOLD-CUSTOM",
        mt5_symbol_dxy="DXY-CUSTOM.",
    )
    symbol_map = SymbolMap.from_settings(settings)
    assert symbol_map.symbol_for("gold") == "GOLD-CUSTOM"
    assert symbol_map.symbol_for("dxy") == "DXY-CUSTOM."
    assert symbol_map.roles() == ("gold", "dxy")


def test_symbol_map_defaults_match_broker_facts() -> None:
    symbol_map = SymbolMap.from_settings(Settings(_env_file=None))
    assert symbol_map.gold == "XAUUSD-VIP"
    assert symbol_map.dxy == "USDX."


def test_registry_raises_for_unset_role_then_returns_registered_spec() -> None:
    registry = SymbolRegistry(symbol_map=SymbolMap.from_settings(Settings(_env_file=None)))
    with pytest.raises(SymbolMissing):
        registry.spec_for("gold")
    spec = make_spec(GOLD)
    registry.set_spec(spec)
    assert registry.spec_for("gold") is spec
    assert registry.get_spec(GOLD) is spec
    assert registry.has(GOLD) is True
    with pytest.raises(SymbolMissing):
        registry.spec_for("dxy")


async def test_registry_load_selects_via_the_client() -> None:
    broker = FakeBroker()
    broker.hidden(DXY)
    registry = SymbolRegistry(symbol_map=SymbolMap.from_settings(Settings(_env_file=None)))
    spec = await registry.load(broker, "dxy")
    assert spec.symbol == DXY
    assert spec.visible is True
    assert registry.spec_for("dxy") == spec


def test_symbol_spec_never_hardcodes_metadata() -> None:
    spec = make_spec(GOLD, digits=2, point=0.01, contract_size=100.0)
    assert spec == SymbolSpec(
        symbol=GOLD,
        digits=2,
        point=0.01,
        contract_size=100.0,
        tick_value=1.0,
        volume_min=0.01,
        volume_step=0.01,
        visible=True,
    )


def test_timeframe_literal_is_exhaustive() -> None:
    assert set(get_args(Timeframe)) == {"M1", "M5", "M15", "H1", "H4"}


def make_deal(*, ticket: int, time_ms: int) -> DealData:
    return DealData(
        ticket=ticket,
        position_id=ticket,
        symbol=GOLD,
        side="long",
        volume=0.1,
        price=1900.0,
        profit=1.0,
        time_ms=time_ms,
    )
