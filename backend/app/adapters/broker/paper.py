from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.adapters.broker.base import BrokerAdapter
from app.domain.enums import OrderSide, OrderStatus, OrderType, TradingMode
from app.domain.schemas import AccountSnapshot, Order, Position, Quote, utc_now


class PaperBroker(BrokerAdapter):
    def __init__(
        self,
        starting_equity: float = 2000.0,
        slippage_bps: float = 8.0,
        stale_after_seconds: float = 30.0,
        max_fill_participation: float = 0.001,
        mode: TradingMode = TradingMode.PAPER,
        now_provider: Callable[[], datetime] = utc_now,
    ):
        self.now_provider = now_provider
        self.account = AccountSnapshot(
            mode=mode,
            equity=starting_equity,
            buying_power=starting_equity,
            cash=starting_equity,
        )
        self.positions: dict[str, Position] = {}
        self.orders: dict[str, Order] = {}
        self.quotes: dict[str, Quote] = {}
        self.client_order_ids: set[str] = set()
        self.market_open = True
        self.starting_equity = starting_equity
        self.peak_equity = starting_equity
        self.realized_pnl = 0.0
        self.slippage_bps = slippage_bps
        self.stale_after_seconds = stale_after_seconds
        self.max_fill_participation = max_fill_participation
        now = self.now_provider()
        self.period_keys = self._period_keys(now)
        self.period_baselines = {
            "day": starting_equity,
            "week": starting_equity,
            "month": starting_equity,
        }

    def set_quote(self, quote: Quote) -> None:
        self.quotes[quote.symbol] = quote
        if quote.symbol in self.positions:
            position = self.positions[quote.symbol]
            position.market_price = quote.last
            position.unrealized_pnl = (quote.last - position.avg_entry_price) * position.qty
            position.high_water_mark = max(position.high_water_mark or quote.last, quote.last)
            position.low_water_mark = min(position.low_water_mark or quote.last, quote.last)

    def set_market_open(self, is_open: bool) -> None:
        self.market_open = is_open

    def mark_quote_stale(self, symbol: str) -> None:
        quote = self.quotes.get(symbol)
        if quote:
            quote.timestamp = datetime.fromtimestamp(0, tz=UTC)

    def snapshot_state(self) -> dict[str, object]:
        return {
            "account": self.account.model_dump(mode="json"),
            "positions": {
                symbol: position.model_dump(mode="json")
                for symbol, position in self.positions.items()
            },
            "orders": {
                order_id: order.model_dump(mode="json")
                for order_id, order in self.orders.items()
            },
            "realized_pnl": self.realized_pnl,
            "client_order_ids": sorted(self.client_order_ids),
            "peak_equity": self.peak_equity,
            "period_keys": dict(self.period_keys),
            "period_baselines": dict(self.period_baselines),
        }

    def restore_state(self, state: dict[str, object]) -> None:
        account = state.get("account")
        if isinstance(account, dict):
            self.account = AccountSnapshot.model_validate(account)
        raw_positions = state.get("positions")
        if isinstance(raw_positions, dict):
            self.positions = {
                symbol: Position.model_validate(payload)
                for symbol, payload in raw_positions.items()
                if isinstance(payload, dict)
            }
        raw_orders = state.get("orders")
        if isinstance(raw_orders, dict):
            self.orders = {
                order_id: Order.model_validate(payload)
                for order_id, payload in raw_orders.items()
                if isinstance(payload, dict)
            }
        self.realized_pnl = float(
            state.get("realized_pnl") or self.account.realized_pnl or 0
        )
        self.client_order_ids = set(state.get("client_order_ids") or [])
        self.peak_equity = float(
            state.get("peak_equity") or self.account.equity or self.starting_equity
        )
        raw_period_keys = state.get("period_keys")
        if isinstance(raw_period_keys, dict):
            self.period_keys = {
                "day": str(raw_period_keys.get("day") or ""),
                "week": str(raw_period_keys.get("week") or ""),
                "month": str(raw_period_keys.get("month") or ""),
            }
        else:
            self.period_keys = self._period_keys(self.now_provider())
        raw_period_baselines = state.get("period_baselines")
        if isinstance(raw_period_baselines, dict):
            self.period_baselines = {
                "day": float(raw_period_baselines.get("day") or self.account.equity),
                "week": float(raw_period_baselines.get("week") or self.account.equity),
                "month": float(raw_period_baselines.get("month") or self.account.equity),
            }
        else:
            self.period_baselines = {
                "day": self.account.equity,
                "week": self.account.equity,
                "month": self.account.equity,
            }

    def exact_equity(self) -> float:
        exposure = sum(
            position.qty * position.market_price for position in self.positions.values()
        )
        return self.account.cash + exposure

    async def get_account(self) -> AccountSnapshot:
        unrealized = sum(
            position.unrealized_pnl for position in self.positions.values()
        )
        equity = self.exact_equity()
        self.peak_equity = max(self.peak_equity, equity)
        drawdown = max(0.0, self.peak_equity - equity)
        now = self.now_provider()
        self._roll_period_baselines(now, equity)
        self.account.equity = round(equity, 2)
        self.account.buying_power = max(0, round(self.account.cash, 2))
        self.account.realized_pnl = round(self.realized_pnl, 2)
        self.account.unrealized_pnl = round(unrealized, 2)
        self.account.open_pl = round(unrealized, 2)
        self.account.day_pnl = round(equity - self.period_baselines["day"], 2)
        self.account.week_pnl = round(equity - self.period_baselines["week"], 2)
        self.account.month_pnl = round(equity - self.period_baselines["month"], 2)
        self.account.current_drawdown = round(drawdown, 2)
        self.account.max_drawdown = max(
            self.account.max_drawdown,
            round(drawdown, 2),
        )
        self.account.updated_at = now
        return self.account

    async def get_positions(self) -> list[Position]:
        return list(self.positions.values())

    async def get_orders(self) -> list[Order]:
        return list(self.orders.values())

    async def get_buying_power(self) -> float:
        return (await self.get_account()).buying_power

    async def get_market_clock(self) -> dict[str, object]:
        now = self.now_provider()
        return {
            "is_open": self.market_open,
            "timestamp": now.isoformat(),
            "next_open": None,
            "next_close": None,
        }

    async def submit_order(self, order: Order) -> Order:
        order.status = OrderStatus.SUBMITTED
        order.submitted_at = self.now_provider()
        order.remaining_qty = order.qty
        quote = self.quotes.get(order.symbol)
        rejection = self._preflight_rejection(order, quote)
        if rejection:
            order.status = OrderStatus.REJECTED
            order.rejection_reason = rejection
            self.orders[order.id] = order
            return order

        assert quote is not None
        order.submitted_quote_timestamp = quote.timestamp
        fill_price = self._fill_price(order, quote)
        if fill_price is None:
            order.status = OrderStatus.ACCEPTED
            self.orders[order.id] = order
            self.client_order_ids.add(order.client_order_id)
            return order

        fill_qty = self._fillable_qty(order, quote, fill_price)
        if fill_qty <= 0:
            order.status = OrderStatus.REJECTED
            order.rejection_reason = "Insufficient buying power"
            self.orders[order.id] = order
            return order

        notional = fill_qty * fill_price
        existing = self.positions.get(order.symbol)
        if order.side == OrderSide.BUY:
            self.account.cash -= notional
            if existing:
                total_qty = existing.qty + fill_qty
                existing.avg_entry_price = (
                    existing.avg_entry_price * existing.qty + fill_price * fill_qty
                ) / total_qty
                existing.qty = total_qty
                existing.market_price = fill_price
                existing.unrealized_pnl = (
                    fill_price - existing.avg_entry_price
                ) * existing.qty
            else:
                self.positions[order.symbol] = Position(
                    symbol=order.symbol,
                    qty=fill_qty,
                    avg_entry_price=fill_price,
                    market_price=fill_price,
                    high_water_mark=fill_price,
                    low_water_mark=fill_price,
                )
        else:
            if existing:
                sell_qty = min(existing.qty, fill_qty)
                proceeds = sell_qty * fill_price
                self.account.cash += proceeds
                self.realized_pnl += (
                    fill_price - existing.avg_entry_price
                ) * sell_qty
                existing.qty -= sell_qty
                existing.market_price = fill_price
                existing.unrealized_pnl = (
                    fill_price - existing.avg_entry_price
                ) * existing.qty
                if existing.qty <= 0:
                    self.positions.pop(order.symbol, None)
            else:
                order.status = OrderStatus.REJECTED
                order.rejection_reason = "No paper position to sell"
                self.orders[order.id] = order
                return order

        order.filled_qty = round(fill_qty, 6)
        order.remaining_qty = max(0.0, round(order.qty - fill_qty, 6))
        order.status = (
            OrderStatus.FILLED
            if order.remaining_qty == 0
            else OrderStatus.PARTIALLY_FILLED
        )
        order.filled_at = self.now_provider()
        order.filled_avg_price = fill_price
        order.slippage = round(abs(fill_price - quote.last), 4)
        self.orders[order.id] = order
        self.client_order_ids.add(order.client_order_id)
        await self.get_account()
        return order

    async def replace_order(self, order_id: str, order: Order) -> Order:
        self.orders[order_id] = order
        return order

    async def cancel_order(self, order_id: str) -> None:
        if order_id in self.orders:
            self.orders[order_id].status = OrderStatus.CANCELED

    async def cancel_all_orders(self) -> None:
        for order in self.orders.values():
            if order.status not in {
                OrderStatus.FILLED,
                OrderStatus.CANCELED,
                OrderStatus.REJECTED,
            }:
                order.status = OrderStatus.CANCELED

    async def close_position(self, symbol: str) -> Order | None:
        position = self.positions.get(symbol)
        if not position:
            return None
        quote = self.quotes.get(symbol)
        order = Order(
            symbol=symbol,
            side=OrderSide.SELL,
            qty=position.qty,
            order_type=OrderType.MARKET,
            limit_price=quote.bid if quote else position.market_price,
            asset_class=position.asset_class,
        )
        return await self.submit_order(order)

    async def close_all_positions(self) -> list[Order]:
        results: list[Order] = []
        for symbol in list(self.positions):
            order = await self.close_position(symbol)
            if order:
                results.append(order)
        return results

    async def stream_trade_updates(self) -> AsyncIterator[dict[str, object]]:
        if False:
            yield {}

    def _preflight_rejection(
        self,
        order: Order,
        quote: Quote | None,
    ) -> str | None:
        if order.client_order_id in self.client_order_ids:
            return "Duplicate client order id"
        if not self.market_open:
            return "Paper market is closed"
        if quote is None:
            return "No current quote available"
        age = (self.now_provider() - quote.timestamp).total_seconds()
        if age > self.stale_after_seconds:
            return "Stale quote rejected"
        if quote.bid <= 0 or quote.ask <= 0 or quote.last <= 0:
            return "Invalid quote rejected"
        if order.qty <= 0:
            return "Invalid quantity"
        if order.side == OrderSide.SELL and order.symbol not in self.positions:
            return "No paper position to sell"
        return None

    def _fill_price(self, order: Order, quote: Quote) -> float | None:
        slippage = self.slippage_bps / 10_000
        if order.order_type == OrderType.MARKET:
            if order.side == OrderSide.BUY:
                return round(quote.ask * (1 + slippage), 2)
            return round(quote.bid * (1 - slippage), 2)

        if order.order_type == OrderType.MARKETABLE_LIMIT:
            if order.side == OrderSide.BUY:
                candidate = round(quote.ask * (1 + slippage), 2)
                return (
                    candidate
                    if order.limit_price is None or candidate <= order.limit_price
                    else None
                )
            candidate = round(quote.bid * (1 - slippage), 2)
            return (
                candidate
                if order.limit_price is None or candidate >= order.limit_price
                else None
            )

        if order.order_type == OrderType.LIMIT:
            if order.limit_price is None:
                return None
            midpoint = (quote.bid + quote.ask) / 2
            if order.side == OrderSide.BUY and order.limit_price >= quote.ask:
                return round(min(order.limit_price, quote.ask), 2)
            if order.side == OrderSide.SELL and order.limit_price <= quote.bid:
                return round(max(order.limit_price, quote.bid), 2)
            if order.side == OrderSide.BUY and order.limit_price >= midpoint:
                return round(order.limit_price, 2)
            if order.side == OrderSide.SELL and order.limit_price <= midpoint:
                return round(order.limit_price, 2)
            return None

        if order.order_type == OrderType.STOP:
            if order.stop_price is None:
                return None
            triggered = (
                order.side == OrderSide.BUY
                and quote.last >= order.stop_price
                or order.side == OrderSide.SELL
                and quote.last <= order.stop_price
            )
            if not triggered:
                return None
            return self._fill_price(
                order.model_copy(update={"order_type": OrderType.MARKET}),
                quote,
            )

        if order.order_type == OrderType.STOP_LIMIT:
            if order.stop_price is None or order.limit_price is None:
                return None
            triggered = (
                order.side == OrderSide.BUY
                and quote.last >= order.stop_price
                or order.side == OrderSide.SELL
                and quote.last <= order.stop_price
            )
            if not triggered:
                return None
            return self._fill_price(
                order.model_copy(update={"order_type": OrderType.LIMIT}),
                quote,
            )

        return None

    def _fillable_qty(
        self,
        order: Order,
        quote: Quote,
        fill_price: float,
    ) -> float:
        participation_qty = max(1.0, quote.volume * self.max_fill_participation)
        fill_qty = min(order.qty, participation_qty)
        if order.order_type == OrderType.LIMIT and order.limit_price:
            midpoint = (quote.bid + quote.ask) / 2
            inside_spread = (
                order.side == OrderSide.BUY
                and midpoint <= order.limit_price < quote.ask
                or order.side == OrderSide.SELL
                and quote.bid < order.limit_price <= midpoint
            )
            if inside_spread:
                fill_qty = min(fill_qty, max(1.0, order.qty * 0.5))
        if order.side == OrderSide.BUY:
            affordable_qty = self.account.cash / fill_price if fill_price else 0
            if affordable_qty < 1:
                return 0.0
            fill_qty = min(fill_qty, affordable_qty)
        return round(fill_qty, 6)

    def _period_keys(self, value: datetime) -> dict[str, str]:
        market_time = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        local_date = market_time.astimezone(ZoneInfo("America/New_York")).date()
        iso_year, iso_week, _ = local_date.isocalendar()
        return {
            "day": local_date.isoformat(),
            "week": f"{iso_year}-W{iso_week:02d}",
            "month": f"{local_date.year}-{local_date.month:02d}",
        }

    def _roll_period_baselines(self, now: datetime, equity: float) -> None:
        keys = self._period_keys(now)
        for period in ("day", "week", "month"):
            if self.period_keys.get(period) != keys[period]:
                self.period_keys[period] = keys[period]
                self.period_baselines[period] = equity
