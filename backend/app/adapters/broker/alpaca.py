from collections.abc import AsyncIterator
from urllib.parse import urlparse

import httpx

from app.adapters.broker.base import BrokerAdapter
from app.config import Settings
from app.domain.enums import OrderStatus, TradingMode
from app.domain.schemas import AccountSnapshot, Order, Position


class AlpacaBroker(BrokerAdapter):
    def __init__(self, settings: Settings, live: bool = False):
        if live:
            raise RuntimeError("Live order connectivity remains locked")
        self.settings = settings
        self.live = live
        self.base_url = settings.alpaca_live_base_url if live else settings.alpaca_paper_base_url
        self.api_key = settings.alpaca_live_api_key if live else settings.alpaca_paper_api_key
        self.secret_key = settings.alpaca_live_secret_key if live else settings.alpaca_paper_secret_key
        self._validate_paper_endpoint()

    def _validate_paper_endpoint(self) -> None:
        url = urlparse(self.base_url)
        if self.live or (url.scheme, url.netloc, url.path.rstrip("/")) != ("https", "paper-api.alpaca.markets", "") or url.query or url.fragment:
            raise ValueError("Legacy connectivity is paper-only; live endpoints remain locked")

    def _headers(self) -> dict[str, str]:
        self._validate_paper_endpoint()
        if not self.api_key or not self.secret_key:
            raise RuntimeError("Alpaca credentials are not configured")
        return {
            "APCA-API-KEY-ID": self.api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self.secret_key.get_secret_value(),
        }

    async def get_account(self) -> AccountSnapshot:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.get("/v2/account", headers=self._headers())
            response.raise_for_status()
            payload = response.json()
        return AccountSnapshot(
            account_id=payload.get("id", "alpaca"),
            mode=TradingMode.LIVE if self.live else TradingMode.PAPER,
            equity=float(payload.get("equity", 0)),
            buying_power=float(payload.get("buying_power", 0)),
            cash=float(payload.get("cash", 0)),
            pattern_day_trader=bool(payload.get("pattern_day_trader", False)),
            margin_enabled=payload.get("account_type") == "margin",
        )

    async def get_positions(self) -> list[Position]:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.get("/v2/positions", headers=self._headers())
            response.raise_for_status()
            payload = response.json()
        return [
            Position(
                symbol=item["symbol"],
                qty=float(item["qty"]),
                avg_entry_price=float(item["avg_entry_price"]),
                market_price=float(item.get("current_price") or item["avg_entry_price"]),
                unrealized_pnl=float(item.get("unrealized_pl", 0)),
            )
            for item in payload
        ]

    async def get_orders(self) -> list[Order]:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.get("/v2/orders?status=all&limit=100", headers=self._headers())
            response.raise_for_status()
            payload = response.json()
        orders: list[Order] = []
        for item in payload:
            status = OrderStatus(item["status"]) if item.get("status") in OrderStatus else OrderStatus.SUBMITTED
            orders.append(
                Order(
                    id=item["id"],
                    client_order_id=item.get("client_order_id") or item["id"],
                    symbol=item["symbol"],
                    side=item["side"],
                    qty=float(item["qty"]),
                    limit_price=float(item["limit_price"]) if item.get("limit_price") else None,
                    status=status,
                    filled_avg_price=float(item["filled_avg_price"]) if item.get("filled_avg_price") else None,
                )
            )
        return orders

    async def get_buying_power(self) -> float:
        return (await self.get_account()).buying_power

    async def get_market_clock(self) -> dict[str, object]:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.get("/v2/clock", headers=self._headers())
            response.raise_for_status()
            return response.json()

    async def submit_order(self, order: Order) -> Order:
        raise RuntimeError("Use the verified AlpacaPaperBroker execution path")

    async def replace_order(self, order_id: str, order: Order) -> Order:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.patch(
                f"/v2/orders/{order_id}",
                json={"qty": str(order.qty), "limit_price": str(order.limit_price)},
                headers=self._headers(),
            )
            response.raise_for_status()
        return order

    async def cancel_order(self, order_id: str) -> None:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.delete(f"/v2/orders/{order_id}", headers=self._headers())
            response.raise_for_status()

    async def cancel_all_orders(self) -> None:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.delete("/v2/orders", headers=self._headers())
            response.raise_for_status()

    async def close_position(self, symbol: str) -> Order | None:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.delete(f"/v2/positions/{symbol}", headers=self._headers())
            response.raise_for_status()
            item = response.json()
        return Order(symbol=symbol, side=item.get("side", "sell"), qty=float(item.get("qty", 0)))

    async def close_all_positions(self) -> list[Order]:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.delete("/v2/positions", headers=self._headers())
            response.raise_for_status()
            payload = response.json()
        return [Order(symbol=item.get("symbol", ""), side="sell", qty=float(item.get("qty", 0))) for item in payload]

    async def stream_trade_updates(self) -> AsyncIterator[dict[str, object]]:
        if False:
            yield {}
