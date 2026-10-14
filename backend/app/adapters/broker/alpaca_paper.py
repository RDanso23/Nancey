import asyncio
from datetime import datetime
from math import isfinite
from urllib.parse import urlparse

import httpx

from app.adapters.broker.paper import PaperBroker
from app.config import Settings
from app.domain.enums import OrderSide, OrderStatus, OrderType, TradingMode
from app.domain.schemas import AccountSnapshot, Order, Position, utc_now
from app.services.evidence_hooks import observe


class BrokerStateUncertain(RuntimeError):
    pass


TERMINAL = {OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.REJECTED}


class AlpacaPaperBroker(PaperBroker):
    """Paper-only external execution. The cache is never used to manufacture fills."""

    def __init__(self, settings: Settings, transport=None):
        super().__init__(stale_after_seconds=settings.nancy_paper_stale_quote_seconds)
        self.settings = settings
        self.transport = transport
        self._baseline_initialized = False
        self._validate_endpoint()

    def restore_state(self, state):
        super().restore_state(state)
        self._baseline_initialized = True

    def _validate_endpoint(self):
        url = urlparse(self.settings.alpaca_paper_base_url)
        if (
            (url.scheme, url.netloc, url.path.rstrip("/"))
            != ("https", "paper-api.alpaca.markets", "")
            or url.query
            or url.fragment
        ):
            raise ValueError("Only https://paper-api.alpaca.markets is permitted")

    async def _request(self, method, path, **kwargs):
        self._validate_endpoint()
        if not self.settings.is_paper_configured:
            raise BrokerStateUncertain("Alpaca paper credentials missing")
        headers = {
            "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value(),
        }
        async with httpx.AsyncClient(
            base_url=self.settings.alpaca_paper_base_url,
            timeout=10,
            transport=self.transport,
            follow_redirects=False,
        ) as client:
            response = await client.request(method, path, headers=headers, **kwargs)
            if path.startswith("/v2/orders"):
                try:
                    payload = response.json() if response.content else None
                except ValueError:
                    payload = {"response_body_unparseable": True}
                observe(self, "paper.http", {"method": method, "path": path, "request": kwargs.get("json"), "response": payload, "status": response.status_code})
            return response

    async def get_account(self):
        response = await self._request("GET", "/v2/account")
        response.raise_for_status()
        data = response.json()
        required = ("equity", "cash", "buying_power", "last_equity")
        if any(key not in data or not isfinite(float(data[key])) for key in required):
            raise BrokerStateUncertain("Invalid broker account balances")
        if data.get("status") != "ACTIVE" or any(
            data.get(key)
            for key in ("trading_blocked", "account_blocked", "trade_suspended_by_user")
        ):
            raise BrokerStateUncertain("Broker account is not active for trading")
        equity = float(data["equity"])
        if equity <= 0:
            raise BrokerStateUncertain("Broker equity must be positive")
        if not self._baseline_initialized:
            self.starting_equity = equity
            self.day_start_equity = float(data["last_equity"])
            self.peak_equity = equity
            self._baseline_initialized = True
        self.peak_equity = max(self.peak_equity, equity)
        unrealized = sum(p.unrealized_pnl for p in self.positions.values())
        day_pnl = equity - float(data["last_equity"])
        self.account = AccountSnapshot(
            account_id=str(data["id"]),
            mode=TradingMode.PAPER,
            equity=equity,
            cash=float(data["cash"]),
            # Autonomous equities remain cash-funded even on a margin paper account.
            buying_power=max(0, min(float(data["buying_power"]), float(data["cash"]))),
            unrealized_pnl=unrealized,
            open_pl=unrealized,
            day_pnl=day_pnl,
            realized_pnl=self.realized_pnl,
            week_pnl=equity - self.starting_equity,
            month_pnl=equity - self.starting_equity,
            current_drawdown=max(0, self.peak_equity - equity),
            max_drawdown=max(self.account.max_drawdown, self.peak_equity - equity),
            pattern_day_trader=bool(data.get("pattern_day_trader")),
        )
        return self.account

    async def get_positions(self):
        response = await self._request("GET", "/v2/positions")
        response.raise_for_status()
        positions = {}
        for data in response.json():
            if data.get("side", "long") != "long" or float(data["qty"]) <= 0:
                raise BrokerStateUncertain("Unsupported broker position")
            old = self.positions.get(data["symbol"])
            position = (
                old.model_copy()
                if old
                else Position(
                    symbol=data["symbol"],
                    qty=float(data["qty"]),
                    avg_entry_price=float(data["avg_entry_price"]),
                    market_price=float(data["current_price"]),
                )
            )
            position.qty = float(data["qty"])
            position.avg_entry_price = float(data["avg_entry_price"])
            position.market_price = float(data["current_price"])
            position.unrealized_pnl = float(data["unrealized_pl"])
            positions[position.symbol] = position
        self.positions = positions
        return list(positions.values())

    def _order(self, data):
        raw_status = data.get("status")
        statuses = {
            "new": OrderStatus.ACCEPTED,
            "accepted": OrderStatus.ACCEPTED,
            "pending_new": OrderStatus.SUBMITTED,
            "partially_filled": OrderStatus.PARTIALLY_FILLED,
            "filled": OrderStatus.FILLED,
            "canceled": OrderStatus.CANCELED,
            "expired": OrderStatus.CANCELED,
            "rejected": OrderStatus.REJECTED,
            "pending_cancel": OrderStatus.SUBMITTED,
        }
        if raw_status not in statuses:
            raise BrokerStateUncertain("Unrecognized Alpaca order status")
        qty = float(data["qty"])
        filled = float(data.get("filled_qty") or 0)
        order = Order(
            id=data["id"],
            client_order_id=data["client_order_id"],
            symbol=data["symbol"],
            side=data["side"],
            qty=qty,
            order_type=data.get("type", "market"),
            status=statuses[raw_status],
            filled_qty=filled,
            remaining_qty=qty - filled,
            limit_price=float(data["limit_price"]) if data.get("limit_price") else None,
            stop_price=float(data["stop_price"]) if data.get("stop_price") else None,
            filled_avg_price=float(data["filled_avg_price"])
            if data.get("filled_avg_price")
            else None,
            submitted_at=datetime.fromisoformat(data["submitted_at"])
            if data.get("submitted_at")
            else utc_now(),
            filled_at=datetime.fromisoformat(data["filled_at"]) if data.get("filled_at") else None,
        )
        if filled < 0 or filled > qty or (filled > 0 and not order.filled_avg_price):
            raise BrokerStateUncertain("Inconsistent Alpaca fill")
        self.orders[order.id] = order
        return order

    async def get_orders(self):
        response = await self._request("GET", "/v2/orders", params={"status": "open", "limit": 500})
        response.raise_for_status()
        open_orders = response.json()
        if len(open_orders) >= 500:
            raise BrokerStateUncertain("Broker order list may be truncated")
        return [self._order(data) for data in open_orders]

    async def find_order(self, client_order_id):
        response = await self._request(
            "GET",
            "/v2/orders:by_client_order_id",
            params={
                "client_order_id": client_order_id,
            },
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return self._order(response.json())

    async def get_market_clock(self):
        response = await self._request("GET", "/v2/clock")
        response.raise_for_status()
        return response.json()

    async def submit_order(self, order):
        async with self._order_lock:
            previous = self.positions.get(order.symbol)
            cost_basis = previous.avg_entry_price if previous else 0
            rejection = self._preflight_rejection(order, self.quotes.get(order.symbol))
            if rejection and rejection != "Duplicate client order id":
                order.status = OrderStatus.REJECTED
                order.rejection_reason = rejection
                return order
            existing = await self.find_order(order.client_order_id)
            if existing is not None:
                return await self._settle(existing)
            await self.get_account()
            asset_response = await self._request("GET", f"/v2/assets/{order.symbol}")
            asset_response.raise_for_status()
            asset = asset_response.json()
            if not asset.get("tradable") or asset.get("status") != "active":
                order.status = OrderStatus.REJECTED
                order.rejection_reason = "Asset inactive or trading halted"
                return order
            clock = await self.get_market_clock()
            if not clock.get("is_open") and not order.extended_hours:
                order.status = OrderStatus.REJECTED
                order.rejection_reason = "Broker market closed"
                return order
            kind = (
                "limit"
                if order.order_type == OrderType.MARKETABLE_LIMIT
                else order.order_type.value
            )
            if order.extended_hours and kind != "limit":
                order.status = OrderStatus.REJECTED
                order.rejection_reason = "Extended hours require limit orders"
                return order
            if order.qty != int(order.qty) or len(order.client_order_id) > 48:
                raise BrokerStateUncertain("Invalid autonomous order quantity or client ID")
            quote = self.quotes[order.symbol]
            if (
                order.side == OrderSide.BUY
                and order.qty * max(quote.ask, order.limit_price or 0) > self.account.buying_power
            ):
                order.status = OrderStatus.REJECTED
                order.rejection_reason = "Insufficient buying power"
                return order
            payload = {
                "symbol": order.symbol,
                "qty": str(int(order.qty)),
                "side": order.side.value,
                "type": kind,
                "time_in_force": "day",
                "client_order_id": order.client_order_id,
                "extended_hours": order.extended_hours,
            }
            if order.limit_price is not None:
                payload["limit_price"] = str(order.limit_price)
            if order.stop_price is not None:
                payload["stop_price"] = str(order.stop_price)
            try:
                response = await self._request("POST", "/v2/orders", json=payload)
                if response.status_code in {403, 422}:
                    found = await self.find_order(order.client_order_id)
                    if found:
                        return await self._settle(found)
                    order.status = OrderStatus.REJECTED
                    order.rejection_reason = f"Alpaca rejected order ({response.status_code})"
                    return order
                response.raise_for_status()
                result = self._order(response.json())
            except httpx.HTTPError as exc:
                # Never POST twice after a timeout: lookup may prove it was accepted.
                found = await self.find_order(order.client_order_id)
                if found is None:
                    raise BrokerStateUncertain(
                        "Order acknowledgement uncertain; reconciliation required"
                    ) from exc
                result = found
            result = await self._settle(result)
            if (
                order.side == OrderSide.SELL
                and result.filled_qty > 0
                and result.client_order_id not in self.client_order_ids
            ):
                self.realized_pnl += (result.filled_avg_price - cost_basis) * result.filled_qty
            self.client_order_ids.add(result.client_order_id)
            return result

    async def _settle(self, order):
        deadline = asyncio.get_running_loop().time() + self.settings.nancy_alpaca_order_wait_seconds
        while order.status not in TERMINAL and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(self.settings.nancy_alpaca_order_poll_seconds)
            order = await self.find_order(order.client_order_id)
            if order is None:
                raise BrokerStateUncertain("Submitted order disappeared")
        if order.status not in TERMINAL:
            await self.cancel_order(order.id)
            order = await self.find_order(order.client_order_id)
        if order is None or order.status not in TERMINAL:
            raise BrokerStateUncertain("Order cancellation/fill remains uncertain")
        await self.get_positions()
        return order

    async def cancel_order(self, order_id):
        response = await self._request("DELETE", f"/v2/orders/{order_id}")
        if response.status_code not in {204, 404, 422}:
            response.raise_for_status()

    async def cancel_all_orders(self):
        response = await self._request("DELETE", "/v2/orders")
        response.raise_for_status()
        if await self.get_orders():
            raise BrokerStateUncertain("Open orders remain after cancellation")

    async def replace_order(self, order_id, order):
        raise BrokerStateUncertain("Autonomous order replacement is disabled")
