import pytest

from app.adapters.broker.paper import PaperBroker
from app.domain.enums import OrderSide, OrderStatus, OrderType
from app.domain.schemas import Order, Quote


@pytest.mark.asyncio
async def test_paper_broker_partial_sell_leaves_residual_position():
    # Regression: a partial liquidation must never be treated as a fully closed position.
    broker = PaperBroker(starting_equity=2000, max_fill_participation=0.001)
    quote = Quote(symbol="TEST", bid=99.9, ask=100.1, last=100, volume=1000, avg_volume=1000)
    broker.set_quote(quote)
    buy = await broker.submit_order(Order(symbol="TEST", side=OrderSide.BUY, qty=5, order_type=OrderType.MARKET))
    assert buy.status == OrderStatus.PARTIALLY_FILLED
    assert buy.filled_qty == 1

    # Build a larger position across separate fills so a sell request can also partial fill.
    for _ in range(4):
        order = await broker.submit_order(Order(symbol="TEST", side=OrderSide.BUY, qty=1, order_type=OrderType.MARKET))
        assert order.filled_qty == 1
    assert broker.positions["TEST"].qty == 5

    sell = await broker.submit_order(Order(symbol="TEST", side=OrderSide.SELL, qty=5, order_type=OrderType.MARKET))
    assert sell.status == OrderStatus.PARTIALLY_FILLED
    assert sell.filled_qty == 1
    assert broker.positions["TEST"].qty == 4
