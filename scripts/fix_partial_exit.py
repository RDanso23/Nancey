from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def replace(path: str, old: str, new: str) -> None:
    target = ROOT / path
    text = target.read_text()
    if old not in text:
        raise RuntimeError(f"patch pattern not found in {path}")
    target.write_text(text.replace(old, new, 1))


paper_old = '''    async def _exit_position(self, managed: ManagedPosition, reason: str) -> PositionManagementDecision:
        order = await self.broker.submit_order(
            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=managed.qty, order_type=OrderType.MARKET)
        )
        exit_price = order.filled_avg_price or managed.current_price
        realized = (exit_price - managed.entry_price) * order.filled_qty
        managed.current_price = exit_price
        managed.last_action = reason
        journal = await self._load_journal(managed.journal_id)
        if journal:
            journal.decision = JournalDecision.EXITED
            journal.exit = {"reason": reason, "order": order.model_dump(mode="json"), "price": exit_price}
            journal.realized_pnl = round(realized, 2)
            journal.pnl_pct = round((exit_price - managed.entry_price) / managed.entry_price, 4)
            journal.max_favorable_excursion = round(managed.max_favorable_excursion, 2)
            journal.max_adverse_excursion = round(managed.max_adverse_excursion, 2)
            journal.holding_time_seconds = (utc_now() - managed.opened_at).total_seconds()
            journal.management_actions.append({"action": reason, "timestamp": utc_now().isoformat()})
            await self.repository.update_journal(journal)
        await self.repository.close_position(managed)
        self.positions.pop(managed.symbol, None)
        return PositionManagementDecision(
            symbol=managed.symbol,
            action="exit",
            reason=reason,
            qty=order.filled_qty,
            order=order,
            price=exit_price,
        )

    async def _exit_all_positions(self, reason: str) -> None:
        for managed in list(self.positions.values()):
            await self._exit_position(managed, reason)
'''

paper_new = '''    async def _exit_position(self, managed: ManagedPosition, reason: str) -> PositionManagementDecision:
        requested_qty = managed.qty
        order = await self.broker.submit_order(
            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=requested_qty, order_type=OrderType.MARKET)
        )
        if order.status not in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED} or order.filled_qty <= 0:
            managed.last_action = "exit_rejected"
            await self.repository.upsert_position(managed, self.status.session_id)
            return PositionManagementDecision(
                symbol=managed.symbol,
                action="exit_rejected",
                reason=order.rejection_reason or f"{reason} exit received no fill",
                qty=0,
                order=order,
                price=managed.current_price,
            )

        exit_price = order.filled_avg_price or managed.current_price
        realized = (exit_price - managed.entry_price) * order.filled_qty
        managed.current_price = exit_price
        remaining_qty = max(0.0, requested_qty - order.filled_qty)
        journal = await self._load_journal(managed.journal_id)

        if remaining_qty > 1e-6:
            managed.qty = remaining_qty
            managed.last_action = f"{reason}_partial_exit"
            await self.repository.upsert_position(managed, self.status.session_id)
            if journal:
                journal.decision = JournalDecision.MANAGED
                journal.realized_pnl = round(journal.realized_pnl + realized, 2)
                journal.management_actions.append(
                    {
                        "action": f"{reason}_partial_exit",
                        "reason": "Exit order partially filled; residual position remains managed",
                        "order": order.model_dump(mode="json"),
                        "realized_pnl": round(realized, 2),
                        "timestamp": utc_now().isoformat(),
                    }
                )
                await self.repository.update_journal(journal)
            return PositionManagementDecision(
                symbol=managed.symbol,
                action="partial_exit",
                reason=f"{reason} partially filled; residual remains open",
                qty=order.filled_qty,
                order=order,
                price=exit_price,
            )

        managed.qty = 0.0
        managed.last_action = reason
        if journal:
            journal.decision = JournalDecision.EXITED
            journal.exit = {"reason": reason, "order": order.model_dump(mode="json"), "price": exit_price}
            journal.realized_pnl = round(journal.realized_pnl + realized, 2)
            journal.pnl_pct = round((exit_price - managed.entry_price) / managed.entry_price, 4)
            journal.max_favorable_excursion = round(managed.max_favorable_excursion, 2)
            journal.max_adverse_excursion = round(managed.max_adverse_excursion, 2)
            journal.holding_time_seconds = (utc_now() - managed.opened_at).total_seconds()
            journal.management_actions.append({"action": reason, "timestamp": utc_now().isoformat()})
            await self.repository.update_journal(journal)
        await self.repository.close_position(managed)
        self.positions.pop(managed.symbol, None)
        return PositionManagementDecision(
            symbol=managed.symbol,
            action="exit",
            reason=reason,
            qty=order.filled_qty,
            order=order,
            price=exit_price,
        )

    async def _exit_all_positions(self, reason: str) -> None:
        for _ in range(100):
            if not self.positions:
                return
            before = sum(managed.qty for managed in self.positions.values())
            for managed in list(self.positions.values()):
                await self._exit_position(managed, reason)
            after = sum(managed.qty for managed in self.positions.values())
            if after >= before - 1e-6:
                break
        if self.positions:
            self.status.risk_events.append("Unable to fully liquidate all paper positions; residual exposure remains")
'''
replace("backend/app/services/paper_session.py", paper_old, paper_new)

replay_old = '''    async def _exit_position(self, managed: ManagedPosition, reason: str) -> PositionManagementDecision:
        assert self.broker is not None
        self.broker.set_market_open(True)
        order = await self.broker.submit_order(
            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=managed.qty, order_type=OrderType.MARKET)
        )
        exit_price = order.filled_avg_price or managed.current_price
        realized = (exit_price - managed.entry_price) * order.filled_qty
        managed.current_price = exit_price
        managed.last_action = reason
        journal = await self._load_journal(managed.journal_id)
        if journal:
            journal.decision = JournalDecision.EXITED
            current = self.status.simulated_clock or utc_now()
            journal.exit = {"reason": reason, "order": order.model_dump(mode="json"), "price": exit_price, "timestamp": current.isoformat()}
            journal.realized_pnl = round(journal.realized_pnl + realized, 2)
            journal.pnl_pct = round((exit_price - managed.entry_price) / managed.entry_price, 4)
            journal.max_favorable_excursion = round(managed.max_favorable_excursion, 2)
            journal.max_adverse_excursion = round(managed.max_adverse_excursion, 2)
            journal.holding_time_seconds = (current - managed.opened_at).total_seconds()
            journal.management_actions.append({"action": reason, "timestamp": current.isoformat()})
            await self.repository.update_replay_journal(journal)
        await self.repository.close_replay_position(managed)
        self.positions.pop(managed.symbol, None)
        return PositionManagementDecision(
            symbol=managed.symbol,
            action="exit",
            reason=reason,
            qty=order.filled_qty,
            order=order,
            price=exit_price,
            timestamp=self.status.simulated_clock or utc_now(),
        )

    async def _exit_all_positions(self, reason: str) -> None:
        for managed in list(self.positions.values()):
            await self._exit_position(managed, reason)
'''

replay_new = '''    async def _exit_position(self, managed: ManagedPosition, reason: str) -> PositionManagementDecision:
        assert self.broker is not None
        self.broker.set_market_open(True)
        requested_qty = managed.qty
        order = await self.broker.submit_order(
            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=requested_qty, order_type=OrderType.MARKET)
        )
        current = self.status.simulated_clock or utc_now()
        if order.status not in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED} or order.filled_qty <= 0:
            managed.last_action = "exit_rejected"
            await self.repository.upsert_replay_position(managed, self.status.session_id)
            return PositionManagementDecision(
                symbol=managed.symbol,
                action="exit_rejected",
                reason=order.rejection_reason or f"{reason} exit received no fill",
                qty=0,
                order=order,
                price=managed.current_price,
                timestamp=current,
            )

        exit_price = order.filled_avg_price or managed.current_price
        realized = (exit_price - managed.entry_price) * order.filled_qty
        managed.current_price = exit_price
        remaining_qty = max(0.0, requested_qty - order.filled_qty)
        journal = await self._load_journal(managed.journal_id)

        if remaining_qty > 1e-6:
            managed.qty = remaining_qty
            managed.last_action = f"{reason}_partial_exit"
            await self.repository.upsert_replay_position(managed, self.status.session_id)
            if journal:
                journal.decision = JournalDecision.MANAGED
                journal.realized_pnl = round(journal.realized_pnl + realized, 2)
                journal.management_actions.append(
                    {
                        "action": f"{reason}_partial_exit",
                        "reason": "Replay exit order partially filled; residual position remains managed",
                        "order": order.model_dump(mode="json"),
                        "realized_pnl": round(realized, 2),
                        "timestamp": current.isoformat(),
                    }
                )
                await self.repository.update_replay_journal(journal)
            return PositionManagementDecision(
                symbol=managed.symbol,
                action="partial_exit",
                reason=f"{reason} partially filled; residual remains open",
                qty=order.filled_qty,
                order=order,
                price=exit_price,
                timestamp=current,
            )

        managed.qty = 0.0
        managed.last_action = reason
        if journal:
            journal.decision = JournalDecision.EXITED
            journal.exit = {"reason": reason, "order": order.model_dump(mode="json"), "price": exit_price, "timestamp": current.isoformat()}
            journal.realized_pnl = round(journal.realized_pnl + realized, 2)
            journal.pnl_pct = round((exit_price - managed.entry_price) / managed.entry_price, 4)
            journal.max_favorable_excursion = round(managed.max_favorable_excursion, 2)
            journal.max_adverse_excursion = round(managed.max_adverse_excursion, 2)
            journal.holding_time_seconds = (current - managed.opened_at).total_seconds()
            journal.management_actions.append({"action": reason, "timestamp": current.isoformat()})
            await self.repository.update_replay_journal(journal)
        await self.repository.close_replay_position(managed)
        self.positions.pop(managed.symbol, None)
        return PositionManagementDecision(
            symbol=managed.symbol,
            action="exit",
            reason=reason,
            qty=order.filled_qty,
            order=order,
            price=exit_price,
            timestamp=current,
        )

    async def _exit_all_positions(self, reason: str) -> None:
        for _ in range(100):
            if not self.positions:
                return
            before = sum(managed.qty for managed in self.positions.values())
            for managed in list(self.positions.values()):
                await self._exit_position(managed, reason)
            after = sum(managed.qty for managed in self.positions.values())
            if after >= before - 1e-6:
                break
        if self.positions:
            self.status.risk_events.append("Unable to fully liquidate all replay positions; residual exposure remains")
'''
replace("backend/app/services/replay_session.py", replay_old, replay_new)

# Ensure paper partial-profit realized P/L is cumulative and journaled.
paper_partial_old = '''        managed.qty = max(0, managed.qty - order.filled_qty)
        managed.partial_profit_taken = True
        managed.stop_price = max(managed.stop_price, managed.entry_price)
        managed.last_action = "partial_profit"
        await self.repository.upsert_position(managed, self.status.session_id)
        await self._append_management_action(managed, "partial_profit", "Target reached; took partial and moved stop toward breakeven", order)
'''
paper_partial_new = '''        realized = ((order.filled_avg_price or managed.current_price) - managed.entry_price) * order.filled_qty
        managed.qty = max(0, managed.qty - order.filled_qty)
        managed.partial_profit_taken = True
        managed.stop_price = max(managed.stop_price, managed.entry_price)
        managed.last_action = "partial_profit"
        await self.repository.upsert_position(managed, self.status.session_id)
        await self._append_management_action(
            managed,
            "partial_profit",
            "Target reached; took partial and moved stop toward breakeven",
            order,
            realized_pnl=realized,
        )
'''
replace("backend/app/services/paper_session.py", paper_partial_old, paper_partial_new)

paper_append_old = '''    async def _append_management_action(
        self, managed: ManagedPosition, action: str, reason: str, order: Order | None = None
    ) -> None:
        journal = await self._load_journal(managed.journal_id)
        if not journal:
            return
        journal.decision = JournalDecision.MANAGED
        journal.management_actions.append(
            {
                "action": action,
                "reason": reason,
                "order": order.model_dump(mode="json") if order else None,
                "timestamp": utc_now().isoformat(),
            }
        )
        await self.repository.update_journal(journal)
'''
paper_append_new = '''    async def _append_management_action(
        self,
        managed: ManagedPosition,
        action: str,
        reason: str,
        order: Order | None = None,
        realized_pnl: float = 0.0,
    ) -> None:
        journal = await self._load_journal(managed.journal_id)
        if not journal:
            return
        journal.decision = JournalDecision.MANAGED
        journal.realized_pnl = round(journal.realized_pnl + realized_pnl, 2)
        journal.management_actions.append(
            {
                "action": action,
                "reason": reason,
                "order": order.model_dump(mode="json") if order else None,
                "realized_pnl": round(realized_pnl, 2),
                "timestamp": utc_now().isoformat(),
            }
        )
        await self.repository.update_journal(journal)
'''
replace("backend/app/services/paper_session.py", paper_append_old, paper_append_new)

# Add regression tests for partial exits retaining residual management.
test_path = ROOT / "tests/backend/test_partial_exit_integrity.py"
test_path.write_text('''import pytest\n\nfrom app.adapters.broker.paper import PaperBroker\nfrom app.domain.enums import OrderSide, OrderStatus, OrderType\nfrom app.domain.schemas import Order, Quote\n\n\n@pytest.mark.asyncio\nasync def test_paper_broker_partial_sell_leaves_residual_position():\n    broker = PaperBroker(starting_equity=2000, max_fill_participation=0.001)\n    quote = Quote(symbol="TEST", bid=99.9, ask=100.1, last=100, volume=1000, avg_volume=1000)\n    broker.set_quote(quote)\n    buy = await broker.submit_order(Order(symbol="TEST", side=OrderSide.BUY, qty=5, order_type=OrderType.MARKET))\n    assert buy.status == OrderStatus.PARTIALLY_FILLED\n    assert buy.filled_qty == 1\n\n    # Build a larger position across separate fills so a sell request can also partial fill.\n    for _ in range(4):\n        order = await broker.submit_order(Order(symbol="TEST", side=OrderSide.BUY, qty=1, order_type=OrderType.MARKET))\n        assert order.filled_qty == 1\n    assert broker.positions["TEST"].qty == 5\n\n    sell = await broker.submit_order(Order(symbol="TEST", side=OrderSide.SELL, qty=5, order_type=OrderType.MARKET))\n    assert sell.status == OrderStatus.PARTIALLY_FILLED\n    assert sell.filled_qty == 1\n    assert broker.positions["TEST"].qty == 4\n''')

# Remove one-time patch files/workflow before validated commit.
Path(__file__).unlink()
workflow = ROOT / ".github/workflows/fix-partial-exit.yml"
if workflow.exists():
    workflow.unlink()

print("partial exit consistency patch applied")
