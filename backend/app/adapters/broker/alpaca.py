from collections.abc import AsyncIterator
from datetime import datetime

import httpx

from app.adapters.broker.base import BrokerAdapter
from app.config import Settings
from app.domain.enums import OrderSide, OrderStatus, OrderType, TradingMode
from app.domain.schemas import AccountSnapshot, Order, Position

ALPACA_STATUS_MAP = {
    "new": OrderStatus.ACCEPTED,
    "accepted": OrderStatus.ACCEPTED,
    "pending_new": OrderStatus.SUBMITTED,
    "accepted_for_bidding": OrderStatus.ACCEPTED,
    "partially_filled": OrderStatus.PARTIALLY_FILLED,
    "filled": OrderStatus.FILLED,
    "pending_cancel": OrderStatus.SUBMITTED,
    "pending_replace": OrderStatus.SUBMITTED,
    "done_for_day": OrderStatus.CANCELED,
    "canceled": OrderStatus.CANCELED,
    "expired": OrderStatus.EXPIRED,
    "replaced": OrderStatus.CANCELED,
    "stopped": OrderStatus.ACCEPTED,
    "rejected": OrderStatus.REJECTED,
    "suspended": OrderStatus.REJECTED,
    "calculated": OrderStatus.FILLED,
}


ORDER_TYPE_TO_ALPACA = {
    OrderType.MARKET: "market",
    OrderType.LIMIT: "limit",
    OrderType.MARKETABLE_LIMIT: "limit",
    OrderType.STOP: "stop",
    OrderType.STOP_LIMIT: "stop_limit",
}


class AlpacaBroker(BrokerAdapter):
    """Trading-API broker adapter. Not selected by NancyRuntime until async fill/restart integration is complete."""

    def __init__(self, settings: Settings, live: bool = False):
        self.settings = settings
        self.live = live
        self.base_url = settings.alpaca_live_base_url if live else settings.alpaca_paper_base_url
        self.api_key = settings.alpaca_live_api_key if live else settings.alpaca_paper_api_key
        self.secret_key = settings.alpaca_live_secret_key if live else settings.alpaca_paper_secret_key

    def _headers(self) -> dict[str, str]:
        if not self.api_key or not self.secret_key:
            raise RuntimeError("Alpaca credentials are not configured")
        return {
            "APCA-API-KEY-ID": self.api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self.secret_key.get_secret_value(),
        }

    @staticmethod
    def _dt(value):
        return datetime.fromisoformat(value) if value else None

    @staticmethod
    def _status(value: str | None) -> OrderStatus:
        return ALPACA_STATUS_MAP.get(value or "", OrderStatus.SUBMITTED)

    def _order_from_payload(self, item: dict, fallback: Order | None = None) -> Order:
        order = fallback or Order(
            symbol=item.get("symbol", ""),
            side=OrderSide(item.get("side", "buy")),
            qty=float(item.get("qty") or 0),
        )
        order.id = item.get("id", order.id)
        order.client_order_id = item.get("client_order_id") or order.client_order_id
        order.status = self._status(item.get("status"))
        order.filled_qty = float(item.get("filled_qty") or 0)
        order.remaining_qty = max(0.0, order.qty - order.filled_qty)
        order.filled_avg_price = float(item["filled_avg_price"]) if item.get("filled_avg_price") else None
        order.limit_price = float(item["limit_price"]) if item.get("limit_price") else order.limit_price
        order.stop_price = float(item["stop_price"]) if item.get("stop_price") else order.stop_price
        order.submitted_at = self._dt(item.get("submitted_at"))
        order.filled_at = self._dt(item.get("filled_at"))
        if order.status == OrderStatus.REJECTED:
            order.rejection_reason = item.get("reject_reason") or item.get("message") or "Alpaca rejected order"
        return order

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
            response = await client.get("/v2/orders", params={"status": "all", "limit": 100}, headers=self._headers())
            response.raise_for_status()
            payload = response.json()
        return [self._order_from_payload(item) for item in payload]

    async def get_buying_power(self) -> float:
        return (await self.get_account()).buying_power

    async def get_market_clock(self) -> dict[str, object]:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.get("/v2/clock", headers=self._headers())
            response.raise_for_status()
            return response.json()

    async def submit_order(self, order: Order) -> Order:
        alpaca_type = ORDER_TYPE_TO_ALPACA.get(order.order_type)
        if alpaca_type is None:
            raise ValueError(f"Unsupported Alpaca equity order type: {order.order_type}")
        payload = {
            "symbol": order.symbol,
            "qty": str(order.qty),
            "side": order.side.value,
            "type": alpaca_type,
            "time_in_force": "day",
            "client_order_id": order.client_order_id,
        }
        if alpaca_type in {"limit", "stop_limit"}:
            if order.limit_price is None:
                raise ValueError("Alpaca limit/stop-limit orders require limit_price")
            payload["limit_price"] = str(order.limit_price)
        if alpaca_type in {"stop", "stop_limit"}:
            if order.stop_price is None:
                raise ValueError("Alpaca stop/stop-limit orders require stop_price")
            payload["stop_price"] = str(order.stop_price)
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.post("/v2/orders", json=payload, headers=self._headers())
            response.raise_for_status()
            item = response.json()
        return self._order_from_payload(item, order)

    async def replace_order(self, order_id: str, order: Order) -> Order:
        payload: dict[str, str] = {"qty": str(order.qty)}
        if order.limit_price is not None:
            payload["limit_price"] = str(order.limit_price)
        if order.stop_price is not None:
            payload["stop_price"] = str(order.stop_price)
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.patch(f"/v2/orders/{order_id}", json=payload, headers=self._headers())
            response.raise_for_status()
            return self._order_from_payload(response.json(), order)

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
        return self._order_from_payload(item)

    async def close_all_positions(self) -> list[Order]:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:
            response = await client.delete("/v2/positions", headers=self._headers())
            response.raise_for_status()
            payload = response.json()
        orders: list[Order] = []
        for item in payload:
            body = item.get("body") if isinstance(item, dict) else None
            if isinstance(body, dict):
                orders.append(self._order_from_payload(body))
        return orders

    async def stream_trade_updates(self) -> AsyncIterator[dict[str, object]]:
        if False:
            yield {}
