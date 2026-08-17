from abc import ABC, abstractmethod

from app.domain.schemas import Bar, DataCapability, Quote


class MarketDataProvider(ABC):
    @abstractmethod
    async def capability(self) -> DataCapability:
        raise NotImplementedError

    @abstractmethod
    async def list_tradable_symbols(self) -> list[str]:
        raise NotImplementedError

    @abstractmethod
    async def get_quote(self, symbol: str) -> Quote:
        raise NotImplementedError

    @abstractmethod
    async def get_bars(self, symbol: str, timeframe: str = "1Min", limit: int = 60) -> list[Bar]:
        raise NotImplementedError

    @abstractmethod
    async def entitlement_test(self) -> DataCapability:
        raise NotImplementedError
