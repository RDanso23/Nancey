"""Offline quote/print execution. Intentionally has no network client."""

from datetime import timedelta
from heapq import merge
from math import floor, isfinite

import pandas as pd

from app.adapters.broker.paper import PaperBroker
from app.domain.enums import AssetClass, OrderSide, OrderStatus, OrderType, TradingMode
from app.domain.monthly import ExecutionAssumptions, fingerprint
from app.domain.schemas import Position
from app.services.market_clock import EASTERN


class MonthlyHistoricalBroker(PaperBroker):
    def __init__(self, tape, starting_equity: float, assumptions: ExecutionAssumptions):
        super().__init__(starting_equity, mode=TradingMode.MONTHLY_HISTORICAL_REPLAY, now_provider=tape.current_time, stale_after_seconds=tape.settings.nancy_paper_stale_quote_seconds)
        self.tape = tape
        self.assumptions = assumptions
        self.account.account_id = "monthly-historical-only"
        self.fills: list[dict] = []
        self.unsettled: list[dict] = []
        self.allocated: dict[str, float] = {}
        self.pending: dict[str, dict] = {}
        self.week_key = self.now_provider().astimezone(EASTERN).date().isocalendar()[:2]
        self.week_start_equity = starting_equity

    async def submit_order(self, order):
        async with self._order_lock:
            existing = next((o for o in self.orders.values() if o.client_order_id == order.client_order_id), None)
            if existing:
                return existing
            return await self._submit_order_locked(order)

    def settled_cash(self):
        day = self.now_provider().astimezone(EASTERN).date().isoformat()
        self.unsettled = [row for row in self.unsettled if row["settles_on"] > day]
        return max(0, self.account.cash - sum(row["amount"] for row in self.unsettled))

    async def get_account(self):
        week = self.now_provider().astimezone(EASTERN).date().isocalendar()[:2]
        if week != self.week_key:
            self.week_key = week
            self.week_start_equity = self.account.equity
        account = await super().get_account()
        account.buying_power = round(self.settled_cash(), 2)
        account.month_pnl = round(account.equity - self.starting_equity, 2)
        account.week_pnl = round(account.equity - self.week_start_equity, 2)
        # Entry fees on still-open shares belong to unrealized net P/L, not closed trades.
        open_fees = sum(row["entry_fees_remaining"] for row in self.book().values())
        account.unrealized_pnl = round(account.unrealized_pnl - open_fees, 2)
        account.open_pl = account.unrealized_pnl
        account.realized_pnl = round(account.equity - self.starting_equity - account.unrealized_pnl, 2)
        return account

    async def _submit_order_locked(self, order):
        order.submitted_at = self.now_provider()
        order.remaining_qty = order.qty
        quote = self.quotes.get(order.symbol)
        rejection = self._preflight_rejection(order, quote)
        if order.asset_class != AssetClass.STOCK:
            rejection = "Historical contract data unavailable: no underlying-based option results"
        if not isfinite(order.qty) or order.qty <= 0 or order.qty != floor(order.qty):
            rejection = "Whole positive equity shares required"
        if not self.tape.status().orders_allowed or self.tape.halted(order.symbol):
            rejection = "Historical market closed or halted"
        if order.side == OrderSide.BUY and quote and order.qty * quote.ask > self.settled_cash():
            rejection = "Insufficient settled buying power"
        if order.side == OrderSide.SELL and order.qty > self.positions.get(order.symbol, Position(symbol=order.symbol, qty=0, avg_entry_price=0, market_price=0)).qty:
            rejection = "No owned shares; shorting disabled"
        self.orders[order.id] = order
        if rejection:
            order.status = OrderStatus.REJECTED
            order.rejection_reason = rejection
            return order
        self.client_order_ids.add(order.client_order_id)
        order.submitted_quote_timestamp = quote.timestamp
        order.status = OrderStatus.ACCEPTED
        ready = order.submitted_at + timedelta(milliseconds=self.assumptions.latency_ms)
        self.pending[order.id] = {"ready": ready, "triggered": order.order_type not in {OrderType.STOP, OrderType.STOP_LIMIT}, "queue": None}
        await self.advance(order.submitted_at + timedelta(seconds=self.assumptions.wait_seconds))
        return order

    async def advance(self, until):
        start = self.now_provider()
        if until < start:
            raise ValueError("Historical execution clock cannot go backwards")
        # Only one pending event per symbol is held by the merge, not a session of ticks.
        events = merge(*(self.tape.execution_events(start, until, symbol) for symbol in sorted({self.orders[k].symbol for k in self.pending})), key=lambda e: (e.available_at, e.timestamp, e.symbol, e.kind))
        for event in events:
            self.tape.set_clock(event.available_at)
            for order_id, state in list(self.pending.items()):
                order = self.orders[order_id]
                if order.status == OrderStatus.CANCELED:
                    self.pending.pop(order_id, None)
                    continue
                if order.symbol != event.symbol or event.available_at < state["ready"]:
                    continue
                if not self.tape.status().orders_allowed or self.tape.halted(order.symbol):
                    continue
                await self._event_fill(order, state, event)
        self.tape.set_clock(until)
        for symbol in self.positions:
            try:
                self.set_quote(await self.tape.get_quote(symbol))
            except RuntimeError:
                # The controller halts on missing management quotes. Never invent a mark.
                pass
        await self.get_account()

    async def _event_fill(self, order, state, event):
        quote = self.tape.latest(order.symbol, "quote")
        if quote is None:
            return
        p = quote.payload
        bid, ask = float(p["bid"]), float(p["ask"])
        if not 0 < bid <= ask or (self.now_provider() - quote.timestamp).total_seconds() > self.stale_after_seconds:
            return
        # Only normal, firm quotes and regular prints support this conservative model.
        if set(p.get("conditions", [])) - {"R", "@"}:
            return
        buy = order.side == OrderSide.BUY
        if not state["triggered"]:
            trigger = ask if buy else bid
            if order.stop_price is None or not (trigger >= order.stop_price if buy else trigger <= order.stop_price):
                return
            state["triggered"] = True
        spread_extra = (ask - bid) * (self.assumptions.spread_multiplier - 1) / 2
        price = (ask + spread_extra if buy else bid - spread_extra) * (1 + (1 if buy else -1) * self.assumptions.slippage_bps / 10000)
        limited = order.order_type in {OrderType.LIMIT, OrderType.STOP_LIMIT, OrderType.MARKETABLE_LIMIT}
        marketable = not limited or (order.limit_price is not None and (price <= order.limit_price if buy else price >= order.limit_price))
        size = 0
        if marketable and event.kind == "quote":
            size = float(p.get("ask_size_shares" if buy else "bid_size_shares", 0)) * self.assumptions.participation
        elif limited and event.kind == "trade" and order.limit_price is not None:
            t = event.payload
            if set(t.get("conditions", [])) - {"@"}:
                return
            print_price = float(t["price"])
            if not (print_price <= order.limit_price if buy else print_price >= order.limit_price):
                return
            if state["queue"] is None:
                state["queue"] = float(p.get("bid_size_shares" if buy else "ask_size_shares", 0)) * self.assumptions.queue_ahead_multiplier
            volume = float(t["size"])
            behind = max(0, volume - state["queue"])
            state["queue"] = max(0, state["queue"] - volume)
            size = behind * self.assumptions.participation
            price = order.limit_price
        event_key = fingerprint(event)
        size = floor(max(0, size - self.allocated.get(event_key, 0)))
        qty = min(order.remaining_qty or 0, size)
        fees_per_share = self.assumptions.fee_per_share + (0 if buy else price * self.assumptions.sell_fee_bps / 10000)
        if buy:
            qty = min(qty, floor(self.settled_cash() / (price + fees_per_share)))
        if qty <= 0 or price <= 0:
            return
        fees = qty * fees_per_share
        self.allocated[event_key] = self.allocated.get(event_key, 0) + qty
        existing = self.positions.get(order.symbol)
        if buy:
            self.account.cash -= qty * price + fees
            if existing:
                existing.avg_entry_price = (existing.avg_entry_price * existing.qty + qty * price) / (existing.qty + qty)
                existing.qty += qty
                existing.market_price = price
            else:
                self.positions[order.symbol] = Position(symbol=order.symbol, qty=qty, avg_entry_price=price, market_price=price, opened_at=self.now_provider())
        else:
            if not existing or qty > existing.qty:
                raise RuntimeError("Historical position ownership mismatch")
            proceeds = qty * price - fees
            self.account.cash += proceeds
            self.realized_pnl += qty * (price - existing.avg_entry_price) - fees
            session = pd.Timestamp(self.now_provider().astimezone(EASTERN).date())
            next_day = self.tape.exchange.calendar.next_session(session).date().isoformat()
            self.unsettled.append({"amount": proceeds, "settles_on": next_day})
            existing.qty -= qty
            if existing.qty <= 0:
                self.positions.pop(order.symbol)
        previous = order.filled_qty
        order.filled_qty += qty
        order.remaining_qty = order.qty - order.filled_qty
        order.filled_avg_price = ((order.filled_avg_price or 0) * previous + qty * price) / order.filled_qty
        order.fees += fees
        cost = qty * abs(price - (bid + ask) / 2)
        order.slippage += cost / max(order.qty, 1)
        order.filled_at = self.now_provider()
        order.status = OrderStatus.FILLED if order.remaining_qty == 0 else OrderStatus.PARTIALLY_FILLED
        self.fills.append({"sequence": len(self.fills), "symbol": order.symbol, "order_sequence": list(self.orders).index(order.id), "side": order.side.value, "qty": qty, "price": price, "fees": fees, "slippage": cost, "timestamp": self.now_provider().isoformat(), "source_event": event_key})
        if order.remaining_qty == 0:
            self.pending.pop(order.id, None)

    def book(self):
        rows = {}
        for fill in self.fills:
            row = rows.setdefault(fill["symbol"], {"qty": 0., "cost": 0., "entry_fees_remaining": 0.})
            if fill["side"] == "buy":
                row["qty"] += fill["qty"]
                row["cost"] += fill["qty"] * fill["price"]
                row["entry_fees_remaining"] += fill["fees"]
            else:
                fraction = fill["qty"] / row["qty"]
                row["cost"] *= 1 - fraction
                row["entry_fees_remaining"] *= 1 - fraction
                row["qty"] -= fill["qty"]
        return {k: v for k, v in rows.items() if v["qty"] > 0}

    def snapshot_state(self):
        return {**super().snapshot_state(), "fills": self.fills, "unsettled": self.unsettled, "allocated": self.allocated, "pending": {key: {**value, "ready": value["ready"].isoformat()} for key, value in self.pending.items()}, "quotes": {k: v.model_dump(mode="json") for k, v in self.quotes.items()}, "week_key": self.week_key, "week_start_equity": self.week_start_equity}

    async def cancel_order(self, order_id):
        await super().cancel_order(order_id)
        self.pending.pop(order_id, None)

    async def cancel_all_orders(self):
        await super().cancel_all_orders()
        self.pending.clear()

    def restore_state(self, state):
        from datetime import datetime

        from app.domain.schemas import Quote

        if state["account"]["mode"] != TradingMode.MONTHLY_HISTORICAL_REPLAY.value or state["account"]["account_id"] != "monthly-historical-only":
            raise ValueError("Historical checkpoint account-mode mismatch")
        super().restore_state(state)
        self.realized_pnl = float(state["realized_pnl"])
        self.fills = state["fills"]
        self.unsettled = state["unsettled"]
        self.allocated = state["allocated"]
        self.week_key = tuple(state["week_key"])
        self.week_start_equity = state["week_start_equity"]
        self.quotes = {k: Quote.model_validate(v) for k, v in state["quotes"].items()}
        self.pending = {k: {**v, "ready": datetime.fromisoformat(v["ready"])} for k, v in state["pending"].items()}
        if any(k not in self.orders or self.orders[k].status not in {OrderStatus.ACCEPTED, OrderStatus.PARTIALLY_FILLED} for k in self.pending):
            raise ValueError("Historical pending-order checkpoint inconsistent")

    async def replace_order(self, order_id, order):
        raise RuntimeError("Historical replacement requires explicit cancel and new order")
