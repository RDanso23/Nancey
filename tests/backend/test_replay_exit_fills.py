from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.replay_session import ReplayPracticeTrader


@pytest.mark.asyncio
@pytest.mark.parametrize("qty, price, action", [(0, None, "exit_rejected"), (1, 101, "partial_exit")])
async def test_unfilled_or_partial_exit_keeps_position(qty, price, action):
    trader = object.__new__(ReplayPracticeTrader)
    order = SimpleNamespace(filled_qty=qty, filled_avg_price=price, rejection_reason="stale")
    # Use the real schema so management decisions validate order data.
    from app.domain.enums import OrderSide, OrderType
    from app.domain.schemas import Order
    order = Order(symbol="META", side=OrderSide.SELL, qty=2, order_type=OrderType.MARKET,
                  filled_qty=qty, filled_avg_price=price, rejection_reason="stale")
    trader.broker = SimpleNamespace(set_market_open=Mock(), submit_order=AsyncMock(return_value=order))
    trader.repository = SimpleNamespace(upsert_replay_position=AsyncMock(), close_replay_position=AsyncMock())
    trader.status = SimpleNamespace(session_id="test")
    managed = SimpleNamespace(symbol="META", qty=2, entry_price=100, current_price=101)
    trader.positions = {"META": managed}
    trader._append_management_action = AsyncMock()
    result = await trader._exit_position(managed, "test")
    assert result.action == action
    assert "META" in trader.positions
    assert managed.qty == 2 - qty
    trader.repository.close_replay_position.assert_not_awaited()
