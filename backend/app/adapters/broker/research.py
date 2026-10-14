"""Offline research execution reuses costs/settlement, not verified admission."""

import copy

from app.adapters.broker.monthly import MonthlyHistoricalBroker
from app.domain.enums import OrderSide, OrderStatus, TradingMode
from app.services.market_clock import EASTERN


class ResearchBroker(MonthlyHistoricalBroker):
    def __init__(self, tape, starting_equity, assumptions):
        super().__init__(tape, starting_equity, assumptions)
        self.account.mode = TradingMode.RESEARCH_BACKTEST
        self.account.account_id = "isolated-research-only"
        self.daily_entry_ids = {}

    async def _submit_order_locked(self, order):
        if not self.tape.execution_reference_ready:
            order.status = OrderStatus.REJECTED
            order.rejection_reason = "Missing halt/LULD or corporate-action reference evidence"
            self.orders[order.id] = order
            return order
        if order.side == OrderSide.BUY and order.symbol not in self.positions:
            day = self.now_provider().astimezone(EASTERN).date().isoformat()
            used = self.daily_entry_ids.get(day, [])
            reserved = {self.orders[key].client_order_id for key in self.pending if self.orders[key].side == OrderSide.BUY and self.orders[key].symbol not in self.positions}
            if len(set(used) | reserved) >= 4:
                order.status = OrderStatus.REJECTED
                order.rejection_reason = "MAX_DAILY_TRADES"
                self.orders[order.id] = order
                return order
        return await super()._submit_order_locked(order)

    async def _event_fill(self, order, state, event):
        initial = order.filled_qty
        new_position = order.side == OrderSide.BUY and order.symbol not in self.positions
        await super()._event_fill(order, state, event)
        if new_position and order.filled_qty > initial:
            day = self.now_provider().astimezone(EASTERN).date().isoformat()
            if order.client_order_id not in self.daily_entry_ids.setdefault(day, []):
                self.daily_entry_ids[day].append(order.client_order_id)
        if order.filled_qty > initial:
            self.fills[-1]["execution_assumptions"] = self.assumptions.model_dump(mode="json")
            self.fills[-1]["mode"] = "HYPOTHETICAL_RESEARCH_FILL"

    def snapshot_state(self):
        return {**super().snapshot_state(), "daily_entry_ids": self.daily_entry_ids}

    def restore_state(self, state):
        if state["account"]["mode"] != TradingMode.RESEARCH_BACKTEST.value or state["account"]["account_id"] != "isolated-research-only":
            raise ValueError("Research account identity mismatch")
        translated = copy.deepcopy(state)
        translated["account"]["mode"] = TradingMode.MONTHLY_HISTORICAL_REPLAY.value
        translated["account"]["account_id"] = "monthly-historical-only"
        super().restore_state(translated)
        self.account.mode = TradingMode.RESEARCH_BACKTEST
        self.account.account_id = "isolated-research-only"
        self.daily_entry_ids = copy.deepcopy(state["daily_entry_ids"])
