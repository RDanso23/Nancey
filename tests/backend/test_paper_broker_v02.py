from datetime import timedelta

import pytest

from app.adapters.broker.paper import PaperBroker
from app.domain.enums import OrderSide, OrderStatus, OrderType
from app.domain.schemas import Order, Quote, utc_now


def quote(
    symbol: str = "MSFT",
    bid: float = 99.9,
    ask: float = 100.1,
    last: float = 100,
    volume: int = 1000,
) -> Quote:
    return Quote(symbol=symbol, bid=bid, ask=ask, last=last, volume=volume, avg_volume=1000)


@pytest.mark.asyncio
async def test_insufficient_buying_power_rejects_order():
    broker = PaperBroker(starting_equity=50)
    broker.set_quote(quote())

    order = await broker.submit_order(Order(symbol="MSFT", side=OrderSide.BUY, qty=2, order_type=OrderType.MARKET))

    assert order.status == OrderStatus.REJECTED
    assert order.rejection_reason == "Insufficient buying power"


@pytest.mark.asyncio
async def test_partial_fill_when_order_exceeds_available_participation():
    broker = PaperBroker(starting_equity=10_000, max_fill_participation=0.001)
    broker.set_quote(quote())

    order = await broker.submit_order(Order(symbol="MSFT", side=OrderSide.BUY, qty=10, order_type=OrderType.MARKET))

    assert order.status == OrderStatus.PARTIALLY_FILLED
    assert order.filled_qty == 1
    assert order.remaining_qty == 9


@pytest.mark.asyncio
async def test_marketable_buy_limit_never_fills_above_stated_limit():
    broker = PaperBroker(starting_equity=10_000, slippage_bps=8)
    broker.set_quote(quote(ask=100.0, last=99.95, volume=100_000))

    order = await broker.submit_order(
        Order(
            symbol="MSFT",
            side=OrderSide.BUY,
            qty=1,
            order_type=OrderType.MARKETABLE_LIMIT,
            limit_price=100.05,
        )
    )

    assert order.status == OrderStatus.FILLED
    assert order.filled_avg_price == 100.05
    assert order.filled_avg_price <= order.limit_price


@pytest.mark.asyncio
async def test_non_marketable_buy_limit_is_not_forced_to_fill():
    broker = PaperBroker(starting_equity=10_000, slippage_bps=8)
    broker.set_quote(quote(ask=100.1, last=100.0, volume=100_000))

    order = await broker.submit_order(
        Order(
            symbol="MSFT",
            side=OrderSide.BUY,
            qty=1,
            order_type=OrderType.MARKETABLE_LIMIT,
            limit_price=100.0,
        )
    )

    assert order.status == OrderStatus.ACCEPTED
    assert order.filled_qty == 0
    assert order.filled_avg_price is None


@pytest.mark.asyncio
async def test_duplicate_order_protection_rejects_second_client_id():
    broker = PaperBroker(starting_equity=10_000)
    broker.set_quote(quote())
    first = Order(client_order_id="same", symbol="MSFT", side=OrderSide.BUY, qty=1, order_type=OrderType.MARKET)
    second = Order(client_order_id="same", symbol="MSFT", side=OrderSide.BUY, qty=1, order_type=OrderType.MARKET)

    await broker.submit_order(first)
    rejected = await broker.submit_order(second)

    assert rejected.status == OrderStatus.REJECTED
    assert rejected.rejection_reason == "Duplicate client order id"


@pytest.mark.asyncio
async def test_stale_quote_rejection():
    broker = PaperBroker(starting_equity=10_000, stale_after_seconds=1)
    old_quote = quote()
    old_quote.timestamp = utc_now() - timedelta(seconds=10)
    broker.set_quote(old_quote)

    order = await broker.submit_order(Order(symbol="MSFT", side=OrderSide.BUY, qty=1, order_type=OrderType.MARKET))

    assert order.status == OrderStatus.REJECTED
    assert order.rejection_reason == "Stale quote rejected"


@pytest.mark.asyncio
async def test_market_closed_rejection():
    broker = PaperBroker(starting_equity=10_000)
    broker.set_quote(quote())
    broker.set_market_open(False)

    order = await broker.submit_order(Order(symbol="MSFT", side=OrderSide.BUY, qty=1, order_type=OrderType.MARKET))

    assert order.status == OrderStatus.REJECTED
    assert order.rejection_reason == "Paper market is closed"


@pytest.mark.asyncio
async def test_stop_order_executes_without_lookahead():
    broker = PaperBroker(starting_equity=10_000, slippage_bps=0)
    broker.set_quote(quote(last=100, volume=10_000))
    entry = await broker.submit_order(Order(symbol="MSFT", side=OrderSide.BUY, qty=2, order_type=OrderType.MARKET))
    assert entry.filled_avg_price == 100.1

    broker.set_quote(quote(bid=94.8, ask=95.0, last=94.9, volume=10_000))
    stop = await broker.submit_order(
        Order(symbol="MSFT", side=OrderSide.SELL, qty=2, order_type=OrderType.STOP, stop_price=95)
    )
    broker.set_quote(quote(bid=200, ask=201, last=200, volume=10_000))

    assert stop.status == OrderStatus.FILLED
    assert stop.filled_avg_price == 94.8
    assert stop.filled_avg_price != 200
