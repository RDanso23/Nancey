from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from app.domain.schemas import AccountSnapshot, Order, Position


class BrokerAdapter(ABC):
    @abstractmethod
    async def get_account(self) -> AccountSnapshot:
        raise NotImplementedError

    @abstractmethod
    async def get_positions(self) -> list[Position]:
        raise NotImplementedError

    @abstractmethod
    async def get_orders(self) -> list[Order]:
        raise NotImplementedError

    @abstractmethod
    async def get_buying_power(self) -> float:
        raise NotImplementedError

    @abstractmethod
    async def get_market_clock(self) -> dict[str, object]:
        raise NotImplementedError

    @abstractmethod
    async def submit_order(self, order: Order) -> Order:
        raise NotImplementedError

    @abstractmethod
    async def replace_order(self, order_id: str, order: Order) -> Order:
        raise NotImplementedError

    @abstractmethod
    async def cancel_order(self, order_id: str) -> None:
        raise NotImplementedError

    @abstractmethod
    async def cancel_all_orders(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def close_position(self, symbol: str) -> Order | None:
        raise NotImplementedError

    @abstractmethod
    async def close_all_positions(self) -> list[Order]:
        raise NotImplementedError

    @abstractmethod
    async def stream_trade_updates(self) -> AsyncIterator[dict[str, object]]:
        raise NotImplementedError
