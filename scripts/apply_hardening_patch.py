from pathlib import Path


def replace_once(path: str, old: str, new: str) -> None:
    file = Path(path)
    text = file.read_text()
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected exactly one match in {path}, found {count}: {old[:100]!r}")
    file.write_text(text.replace(old, new, 1))


PAPER = "backend/app/services/paper_session.py"
REPLAY = "backend/app/services/replay_session.py"
VALIDATION = "backend/app/domain/validation.py"

# Paper: hard drawdown halts cannot be resumed as ordinary user halts.
replace_once(
    PAPER,
    '        "Daily loss halt",\n        "Startup reconciliation failed",',
    '        "Daily loss halt",\n        "Weekly drawdown halt",\n        "Monthly drawdown halt",\n        "Startup reconciliation failed",',
)

replace_once(
    PAPER,
    '''            if "Daily hard-loss threshold reached" in risk_snapshot.blockers:\n                await self.emergency_halt("Daily loss halt")\n''',
    '''            hard_halt_reasons = {\n                "Daily hard-loss threshold reached": "Daily loss halt",\n                "Weekly hard drawdown reached": "Weekly drawdown halt",\n                "Monthly hard drawdown reached": "Monthly drawdown halt",\n            }\n            for blocker, halt_reason in hard_halt_reasons.items():\n                if blocker in risk_snapshot.blockers:\n                    await self.emergency_halt(halt_reason)\n                    break\n''',
)

# Paper: allow the risk manager to evaluate exceptional trades above the normal cap.
replace_once(
    PAPER,
    '''        if self.status.trades_today >= self.settings.nancy_max_trades_per_day:\n            return []\n''',
    '''        if self.status.trades_today >= self.settings.nancy_exceptional_max_trades_per_day:\n            return []\n''',
)
replace_once(
    PAPER,
    '''            if self.status.trades_today >= self.settings.nancy_max_trades_per_day:\n                break\n''',
    '''            if self.status.trades_today >= self.settings.nancy_exceptional_max_trades_per_day:\n                break\n''',
)

# Paper: never force a share above the approved notional cap.
replace_once(
    PAPER,
    '''        price = execution.limit_price or opportunity.quote.ask\n        qty = max(1, int(approval.max_position_value / max(price, 1)))\n        self.status.nancy_state = NancyState.ENTERING\n''',
    '''        price = execution.limit_price or opportunity.quote.ask\n        qty = int(approval.max_position_value / max(price, 1))\n        if qty <= 0:\n            reason = "Approved position cap is below one whole share"\n            journal.decision = JournalDecision.REJECTED\n            journal.rejection_reasons.append(reason)\n            journal.rejection_reason_codes.append(DecisionReasonCode.EXECUTION_REJECTED)\n            await self.repository.append_journal(journal)\n            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}\n        self.status.nancy_state = NancyState.ENTERING\n''',
)

# Paper: stops and targets are based on actual fill, not the pre-fill quote.
replace_once(
    PAPER,
    '''        if filled.status in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED} and filled.filled_qty > 0:\n            journal.decision = JournalDecision.ENTERED\n''',
    '''        if filled.status in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED} and filled.filled_qty > 0:\n            fill_entry = filled.filled_avg_price or price\n            fill_stop = round(fill_entry * (1 - stop_distance_pct), 2)\n            fill_target = round(fill_entry * (1 + stop_distance_pct * 2), 2)\n            journal.stop = fill_stop\n            journal.targets = [fill_target]\n            journal.entry_proposal["filled_entry_price"] = fill_entry\n            journal.decision = JournalDecision.ENTERED\n''',
)
replace_once(
    PAPER,
    '''                entry_price=filled.filled_avg_price or price,\n                current_price=filled.filled_avg_price or price,\n                stop_price=stop_price,\n                initial_stop_price=stop_price,\n                target_price=target_price,\n                trailing_stop_price=stop_price,\n                high_water_mark=filled.filled_avg_price or price,\n                low_water_mark=filled.filled_avg_price or price,\n''',
    '''                entry_price=fill_entry,\n                current_price=fill_entry,\n                stop_price=fill_stop,\n                initial_stop_price=fill_stop,\n                target_price=fill_target,\n                trailing_stop_price=fill_stop,\n                high_water_mark=fill_entry,\n                low_water_mark=fill_entry,\n''',
)

# Paper: do not make stop/target decisions from a stale management quote.
replace_once(
    PAPER,
    '''        for symbol, managed in list(self.positions.items()):\n            quote = await self.market_data.get_quote(symbol)\n            self.broker.set_quote(quote)\n            managed.current_price = quote.last\n''',
    '''        for symbol, managed in list(self.positions.items()):\n            quote = await self.market_data.get_quote(symbol)\n            quote_age = (utc_now() - quote.timestamp).total_seconds()\n            if quote_age > self.settings.nancy_paper_stale_quote_seconds:\n                managed.last_action = "stale_quote_hold"\n                await self.repository.upsert_position(managed, self.status.session_id)\n                decisions.append(\n                    PositionManagementDecision(\n                        symbol=managed.symbol,\n                        action="stale_quote_rejected",\n                        reason=f"Management quote stale by {quote_age:.1f}s; no order sent",\n                    )\n                )\n                continue\n            self.broker.set_quote(quote)\n            managed.current_price = quote.last\n''',
)

# Paper: pyramids pass the full portfolio/sector/concentration risk capacity gate.
replace_once(
    PAPER,
    '''        account = await self.broker.get_account()\n        risk_snapshot = self.risk.snapshot(account, await self.broker.get_positions(), self.status.trades_today)\n        if risk_snapshot.score >= 50:\n            managed.last_action = "pyramid_rejected_risk"\n            await self.repository.upsert_position(managed, self.status.session_id)\n            return PositionManagementDecision(\n                symbol=managed.symbol,\n                action="pyramid_rejected",\n                reason="Risk Meter did not allow adding to winner",\n            )\n        add_value = min(account.buying_power, account.equity * 0.12)\n        qty = int(add_value / max(reference_price, 1))\n''',
    '''        account = await self.broker.get_account()\n        broker_positions = await self.broker.get_positions()\n        proposed_value = min(account.buying_power, account.equity * 0.12)\n        approved, add_value, reasons = self.risk.approve_pyramid(\n            account,\n            broker_positions,\n            managed.symbol,\n            proposed_value,\n            self.status.trades_today,\n        )\n        if not approved:\n            managed.last_action = "pyramid_rejected_risk"\n            await self.repository.upsert_position(managed, self.status.session_id)\n            return PositionManagementDecision(\n                symbol=managed.symbol,\n                action="pyramid_rejected",\n                reason="; ".join(reasons) or "Risk capacity did not allow adding to winner",\n            )\n        qty = int(add_value / max(reference_price, 1))\n''',
)
replace_once(
    PAPER,
    '''        managed.qty += order.filled_qty\n        managed.pyramid_count += 1\n''',
    '''        previous_qty = managed.qty\n        managed.qty += order.filled_qty\n        if managed.qty > 0:\n            managed.entry_price = (\n                managed.entry_price * previous_qty\n                + (order.filled_avg_price or reference_price) * order.filled_qty\n            ) / managed.qty\n        managed.pyramid_count += 1\n''',
)

# Paper: unsuccessful exits stay open and are not journaled as completed trades.
replace_once(
    PAPER,
    '''        order = await self.broker.submit_order(\n            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=managed.qty, order_type=OrderType.MARKET)\n        )\n        exit_price = order.filled_avg_price or managed.current_price\n''',
    '''        order = await self.broker.submit_order(\n            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=managed.qty, order_type=OrderType.MARKET)\n        )\n        if order.status not in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED} or order.filled_qty <= 0:\n            managed.last_action = f"exit_rejected:{reason}"\n            await self.repository.upsert_position(managed, self.status.session_id)\n            return PositionManagementDecision(\n                symbol=managed.symbol,\n                action="exit_rejected",\n                reason=order.rejection_reason or f"Exit {reason} was not filled; position remains open",\n                order=order,\n            )\n        exit_price = order.filled_avg_price or managed.current_price\n''',
)

# Replay: daily/weekly/monthly hard thresholds all halt the replay fail-closed.
replace_once(
    REPLAY,
    '''        if risk_snapshot.score >= 90 or "Daily hard-loss threshold reached" in risk_snapshot.blockers:\n            for blocker in risk_snapshot.blockers:\n                if blocker not in self.status.risk_events:\n                    self.status.risk_events.append(blocker)\n            if "Daily hard-loss threshold reached" in risk_snapshot.blockers:\n                await self.emergency_halt()\n                return {"action": "halted", "reason": "Daily hard-loss threshold reached"}\n''',
    '''        hard_blockers = {\n            "Daily hard-loss threshold reached",\n            "Weekly hard drawdown reached",\n            "Monthly hard drawdown reached",\n        }\n        if risk_snapshot.score >= 90 or hard_blockers.intersection(risk_snapshot.blockers):\n            for blocker in risk_snapshot.blockers:\n                if blocker not in self.status.risk_events:\n                    self.status.risk_events.append(blocker)\n            triggered = next((item for item in hard_blockers if item in risk_snapshot.blockers), None)\n            if triggered:\n                await self.emergency_halt()\n                return {"action": "halted", "reason": triggered}\n''',
)

replace_once(
    REPLAY,
    '''        if self.status.trades_today >= self.settings.nancy_max_trades_per_day:\n            return []\n        assert self.broker is not None\n''',
    '''        if self.status.trades_today >= self.settings.nancy_exceptional_max_trades_per_day:\n            return []\n        assert self.broker is not None\n''',
)
replace_once(
    REPLAY,
    '''            if self.status.trades_today >= self.settings.nancy_max_trades_per_day:\n                break\n''',
    '''            if self.status.trades_today >= self.settings.nancy_exceptional_max_trades_per_day:\n                break\n''',
)

replace_once(
    REPLAY,
    '''        price = execution.limit_price or opportunity.quote.ask\n        qty = max(1, int(approval.max_position_value / max(price, 1)))\n        self.status.nancy_state = NancyState.ENTERING\n''',
    '''        price = execution.limit_price or opportunity.quote.ask\n        qty = int(approval.max_position_value / max(price, 1))\n        if qty <= 0:\n            reason = "Approved position cap is below one whole share"\n            journal.decision = JournalDecision.REJECTED\n            journal.rejection_reasons.append(reason)\n            journal.rejection_reason_codes.append(DecisionReasonCode.EXECUTION_REJECTED)\n            await self.repository.append_replay_journal(journal)\n            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}\n        self.status.nancy_state = NancyState.ENTERING\n''',
)
replace_once(
    REPLAY,
    '''        if filled.status in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED} and filled.filled_qty > 0:\n            journal.decision = JournalDecision.ENTERED\n''',
    '''        if filled.status in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED} and filled.filled_qty > 0:\n            fill_entry = filled.filled_avg_price or price\n            fill_stop = round(fill_entry * (1 - stop_distance_pct), 2)\n            fill_target = round(fill_entry * (1 + stop_distance_pct * 2), 2)\n            journal.stop = fill_stop\n            journal.targets = [fill_target]\n            journal.entry_proposal["filled_entry_price"] = fill_entry\n            journal.decision = JournalDecision.ENTERED\n''',
)
replace_once(
    REPLAY,
    '''                entry_price=filled.filled_avg_price or price,\n                current_price=filled.filled_avg_price or price,\n                stop_price=stop_price,\n                initial_stop_price=stop_price,\n                target_price=target_price,\n                trailing_stop_price=stop_price,\n                high_water_mark=filled.filled_avg_price or price,\n                low_water_mark=filled.filled_avg_price or price,\n''',
    '''                entry_price=fill_entry,\n                current_price=fill_entry,\n                stop_price=fill_stop,\n                initial_stop_price=fill_stop,\n                target_price=fill_target,\n                trailing_stop_price=fill_stop,\n                high_water_mark=fill_entry,\n                low_water_mark=fill_entry,\n''',
)

replace_once(
    REPLAY,
    '''        account = await self.broker.get_account()\n        risk_snapshot = self.risk.snapshot(account, await self.broker.get_positions(), self.status.trades_today, self.status.risk_events)\n        if risk_snapshot.score >= 50:\n            return PositionManagementDecision(symbol=managed.symbol, action="pyramid_rejected", reason="Risk Meter did not allow replay pyramid")\n        add_value = min(account.buying_power, account.equity * 0.12)\n        qty = int(add_value / max(reference_price, 1))\n''',
    '''        account = await self.broker.get_account()\n        broker_positions = await self.broker.get_positions()\n        proposed_value = min(account.buying_power, account.equity * 0.12)\n        approved, add_value, reasons = self.risk.approve_pyramid(\n            account,\n            broker_positions,\n            managed.symbol,\n            proposed_value,\n            self.status.trades_today,\n            self.status.risk_events,\n        )\n        if not approved:\n            return PositionManagementDecision(\n                symbol=managed.symbol,\n                action="pyramid_rejected",\n                reason="; ".join(reasons) or "Risk capacity did not allow replay pyramid",\n            )\n        qty = int(add_value / max(reference_price, 1))\n''',
)

replace_once(
    REPLAY,
    '''        order = await self.broker.submit_order(\n            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=managed.qty, order_type=OrderType.MARKET)\n        )\n        exit_price = order.filled_avg_price or managed.current_price\n''',
    '''        order = await self.broker.submit_order(\n            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=managed.qty, order_type=OrderType.MARKET)\n        )\n        if order.status not in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED} or order.filled_qty <= 0:\n            managed.last_action = f"exit_rejected:{reason}"\n            await self.repository.upsert_replay_position(managed, self.status.session_id)\n            return PositionManagementDecision(\n                symbol=managed.symbol,\n                action="exit_rejected",\n                reason=order.rejection_reason or f"Replay exit {reason} was not filled; position remains open",\n                order=order,\n                timestamp=self.status.simulated_clock or utc_now(),\n            )\n        exit_price = order.filled_avg_price or managed.current_price\n''',
)

# Validation metadata: frozen config must name the source actually selected by replay settings.
replace_once(
    VALIDATION,
    '''        data_provider = (\n            "full_market_historical_unavailable"\n            if request.data_mode == MarketDataMode.FULL_MARKET\n            else "basic_demo_historical"\n        )\n''',
    '''        if self.settings.nancy_replay_historical_source == "alpaca":\n            data_provider = (\n                f"alpaca_{self.settings.nancy_replay_alpaca_feed}_real_1min_bars_modeled_quotes"\n            )\n        else:\n            data_provider = (\n                "full_market_historical_unavailable"\n                if request.data_mode == MarketDataMode.FULL_MARKET\n                else "basic_demo_historical"\n            )\n''',
)
replace_once(
    VALIDATION,
    '''        if request.data_mode == MarketDataMode.FULL_MARKET:\n            combined_quality.notes.append("Full Market historical entitlement unavailable in this environment; comparison uses Basic replay fallback.")\n            combined_quality.substitutions_modeling.append("full_market_historical_fallback_to_basic")\n''',
    '''        if (\n            request.data_mode == MarketDataMode.FULL_MARKET\n            and self.settings.nancy_replay_historical_source != "alpaca"\n        ):\n            combined_quality.notes.append(\n                "Full Market historical entitlement unavailable in this environment; comparison uses Basic replay fallback."\n            )\n            combined_quality.substitutions_modeling.append(\n                "full_market_historical_fallback_to_basic"\n            )\n''',
)

print("Applied targeted Nancy hardening patches.")
