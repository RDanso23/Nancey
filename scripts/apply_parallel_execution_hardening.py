# Trigger: apply the parallel perception/execution hardening exactly once.
from pathlib import Path


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: expected exactly one anchor, found {count}")
    return text.replace(old, new, 1)


def patch_replay() -> None:
    path = Path("backend/app/services/replay_session.py")
    text = path.read_text()

    text = replace_once(
        text,
        '''        self.broker.set_market_open(self.status.market_session.orders_allowed)\n\n        await self._manage_positions()\n        account = await self.broker.get_account()\n''',
        '''        self.broker.set_market_open(self.status.market_session.orders_allowed)\n\n        scan_task = (\n            asyncio.create_task(self.scan_snapshot(limit=30))\n            if self.status.market_session.orders_allowed\n            else None\n        )\n        # Position management and market perception run concurrently. The scanner does not\n        # mutate broker state; final entry approval still re-reads account/positions serially.\n        await self._manage_positions()\n        account = await self.broker.get_account()\n''',
        "replay concurrent scan start",
    )
    text = replace_once(
        text,
        '''            if triggered:\n                await self.emergency_halt()\n                return {"action": "halted", "reason": triggered}\n\n        entries: list[dict[str, object]] = []\n        if self.status.state == ReplaySessionState.RUNNING and self.status.market_session.orders_allowed:\n            entries = await self._scan_and_enter(account)\n''',
        '''            if triggered:\n                if scan_task is not None and not scan_task.done():\n                    scan_task.cancel()\n                    await asyncio.gather(scan_task, return_exceptions=True)\n                await self.emergency_halt()\n                return {"action": "halted", "reason": triggered}\n\n        pre_scanned = await scan_task if scan_task is not None else None\n        entries: list[dict[str, object]] = []\n        if self.status.state == ReplaySessionState.RUNNING and self.status.market_session.orders_allowed:\n            entries = await self._scan_and_enter(\n                account,\n                opportunities=pre_scanned.opportunities if pre_scanned is not None else None,\n            )\n''',
        "replay concurrent scan result",
    )
    text = replace_once(
        text,
        '''    async def _scan_and_enter(self, account: AccountSnapshot) -> list[dict[str, object]]:\n        assert self.broker is not None\n        open_symbols = set(self.positions)\n        opportunities = (await self.scan_snapshot(limit=30)).opportunities\n''',
        '''    async def _scan_and_enter(\n        self,\n        account: AccountSnapshot,\n        opportunities: list[CompositeOpportunity] | None = None,\n    ) -> list[dict[str, object]]:\n        assert self.broker is not None\n        del account\n        open_symbols = set(self.positions)\n        if opportunities is None:\n            opportunities = (await self.scan_snapshot(limit=30)).opportunities\n''',
        "replay scan and enter signature",
    )
    text = replace_once(
        text,
        '''        last_exit = self.last_exit_at.get(opportunity.symbol)\n        if last_exit and now < last_exit + timedelta(minutes=self.settings.nancy_symbol_reentry_cooldown_minutes):\n            reason = "Same-symbol re-entry cooldown active"\n            await self._journal_rejection(opportunity, [reason])\n            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}\n''',
        '''        last_exit = self.last_exit_at.get(opportunity.symbol)\n        if last_exit and now < last_exit + timedelta(minutes=self.settings.nancy_symbol_reentry_cooldown_minutes):\n            reason = "Same-symbol re-entry cooldown active"\n            await self._journal_rejection(opportunity, [reason])\n            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}\n        bounds = self.market_data.session_bounds() if self.market_data else None\n        if bounds and not opportunity.high_conviction_candidate:\n            minutes_to_close = (bounds[1] - now).total_seconds() / 60\n            if minutes_to_close < self.settings.nancy_min_minutes_to_close_for_new_trade:\n                reason = "Too little regular-session time remains for a new non-high-conviction trade"\n                await self._journal_rejection(opportunity, [reason])\n                return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}\n''',
        "replay late entry gate",
    )
    text = replace_once(
        text,
        '''        self.broker.set_quote(opportunity.quote)\n        account = await self.broker.get_account()\n        positions = await self.broker.get_positions()\n        entry_price = opportunity.quote.ask\n''',
        '''        execution_quote = await self.market_data.get_execution_quote(opportunity.symbol)\n        self.broker.set_quote(execution_quote)\n        account = await self.broker.get_account()\n        positions = await self.broker.get_positions()\n        entry_price = execution_quote.ask\n''',
        "replay entry execution quote",
    )
    text = replace_once(
        text,
        '''        journal.scanner_context["replay_mode"] = True\n        journal.scanner_context["market_regime_gate"] = regime.as_dict()\n''',
        '''        journal.scanner_context["replay_mode"] = True\n        journal.scanner_context["market_regime_gate"] = regime.as_dict()\n        journal.scanner_context["execution_quote"] = execution_quote.model_dump(mode="json")\n''',
        "replay execution quote journal",
    )
    text = replace_once(
        text,
        '''        execution = self.execution.plan_entry(opportunity.quote, opportunity.score)\n''',
        '''        execution = self.execution.plan_entry(execution_quote, opportunity.score)\n''',
        "replay execution plan quote",
    )
    text = replace_once(
        text,
        '''        price = execution.limit_price or opportunity.quote.ask\n''',
        '''        price = execution.limit_price or execution_quote.ask\n''',
        "replay execution price",
    )
    text = replace_once(
        text,
        '''            quote = await self.market_data.get_quote(symbol)\n''',
        '''            quote = await self.market_data.get_execution_quote(symbol)\n''',
        "replay management execution quote",
    )
    text = replace_once(
        text,
        '''            elif self.market_data.is_complete():\n                decision = await self._exit_position(managed, "replay_end_of_day")\n''',
        '''            elif (\n                (self.market_data.current_time() - managed.opened_at)\n                >= timedelta(minutes=self.settings.nancy_stalled_trade_minutes)\n                and managed.max_favorable_excursion\n                < (managed.entry_price - managed.initial_stop_price)\n                * managed.qty\n                * self.settings.nancy_stalled_trade_min_mfe_r\n                and quote.last <= managed.entry_price * (1 + initial_risk_pct * 0.35)\n            ):\n                decision = await self._exit_position(managed, "stalled_trade")\n            elif self.market_data.is_complete():\n                decision = await self._exit_position(managed, "replay_end_of_day")\n''',
        "replay stalled trade exit",
    )
    text = replace_once(
        text,
        '''    async def _partial_profit(self, managed: ManagedPosition) -> PositionManagementDecision:\n        assert self.broker is not None\n        qty = max(1, managed.qty // 2)\n''',
        '''    async def _partial_profit(self, managed: ManagedPosition) -> PositionManagementDecision:\n        assert self.broker is not None and self.market_data is not None\n        execution_quote = await self.market_data.get_execution_quote(managed.symbol)\n        self.broker.set_quote(execution_quote)\n        managed.current_price = execution_quote.last\n        qty = max(1, managed.qty // 2)\n''',
        "replay partial execution quote",
    )
    text = replace_once(
        text,
        '''        managed.partial_profit_taken = True\n        managed.stop_price = max(managed.stop_price, managed.entry_price)\n        managed.last_action = "partial_profit"\n''',
        '''        managed.partial_profit_taken = True\n        managed.stop_price = max(managed.stop_price, managed.entry_price)\n        initial_risk = max(managed.entry_price - managed.initial_stop_price, managed.entry_price * 0.005)\n        managed.target_price = round(\n            managed.entry_price + initial_risk * self.settings.nancy_runner_target_r, 2\n        )\n        managed.last_action = "partial_profit_runner_active"\n''',
        "replay runner target",
    )
    text = replace_once(
        text,
        '''    async def _pyramid(self, managed: ManagedPosition, reference_price: float) -> PositionManagementDecision:\n        assert self.broker is not None\n        account = await self.broker.get_account()\n''',
        '''    async def _pyramid(self, managed: ManagedPosition, reference_price: float) -> PositionManagementDecision:\n        assert self.broker is not None and self.market_data is not None\n        execution_quote = await self.market_data.get_execution_quote(managed.symbol)\n        self.broker.set_quote(execution_quote)\n        reference_price = execution_quote.ask\n        account = await self.broker.get_account()\n''',
        "replay pyramid execution quote",
    )
    text = replace_once(
        text,
        '''    async def _exit_position(self, managed: ManagedPosition, reason: str) -> PositionManagementDecision:\n        assert self.broker is not None\n        self.broker.set_market_open(True)\n        requested_qty = managed.qty\n''',
        '''    async def _exit_position(self, managed: ManagedPosition, reason: str) -> PositionManagementDecision:\n        assert self.broker is not None and self.market_data is not None\n        self.broker.set_market_open(True)\n        execution_quote = await self.market_data.get_execution_quote(managed.symbol)\n        self.broker.set_quote(execution_quote)\n        managed.current_price = execution_quote.last\n        requested_qty = managed.qty\n''',
        "replay exit execution quote",
    )
    path.write_text(text)


def patch_paper() -> None:
    path = Path("backend/app/services/paper_session.py")
    text = path.read_text()

    text = replace_once(
        text,
        '''        account = await self.broker.get_account()\n        self.status.nancy_state = NancyState.MANAGING if self.positions else NancyState.SCANNING\n        await self._manage_positions()\n        account = await self.broker.get_account()\n''',
        '''        account = await self.broker.get_account()\n        self.status.nancy_state = NancyState.MANAGING if self.positions else NancyState.SCANNING\n        preliminary_positions = await self.broker.get_positions()\n        preliminary_risk = self.risk.snapshot(\n            account, preliminary_positions, self.status.trades_today, []\n        )\n        scan_task = (\n            asyncio.create_task(\n                self.scanner.scan(account, preliminary_positions, preliminary_risk.score, limit=30)\n            )\n            if market_session.orders_allowed\n            else None\n        )\n        # Keep managing existing positions while independent symbol workers analyze the market.\n        await self._manage_positions()\n        account = await self.broker.get_account()\n''',
        "paper concurrent scan start",
    )
    text = replace_once(
        text,
        '''        entries = []\n        if self.status.state == PaperSessionState.RUNNING and market_session.orders_allowed:\n            entries = await self._scan_and_enter(account)\n''',
        '''        pre_scanned = await scan_task if scan_task is not None else None\n        entries = []\n        if self.status.state == PaperSessionState.RUNNING and market_session.orders_allowed:\n            entries = await self._scan_and_enter(account, opportunities=pre_scanned)\n''',
        "paper concurrent scan result",
    )
    text = replace_once(
        text,
        '''            await asyncio.sleep(self.status.loop_interval_seconds)\n''',
        '''            stream_hub = getattr(self.market_data, "stream_hub", None)\n            if stream_hub is not None and getattr(stream_hub, "enabled", False):\n                batches = await stream_hub.wait_for_spikes(self.status.loop_interval_seconds)\n                if batches:\n                    self.status.last_action = "simultaneous_spike_batch_detected"\n            else:\n                await asyncio.sleep(self.status.loop_interval_seconds)\n''',
        "paper event driven wakeup",
    )
    text = replace_once(
        text,
        '''    async def _scan_and_enter(self, account: AccountSnapshot) -> list[dict[str, object]]:\n        open_symbols = set(self.positions)\n        opportunities = await self.scanner.scan(\n            account,\n            await self.broker.get_positions(),\n            self.risk.snapshot(account, await self.broker.get_positions(), self.status.trades_today).score,\n            limit=30,\n        )\n''',
        '''    async def _scan_and_enter(\n        self,\n        account: AccountSnapshot,\n        opportunities: list[CompositeOpportunity] | None = None,\n    ) -> list[dict[str, object]]:\n        open_symbols = set(self.positions)\n        if opportunities is None:\n            opportunities = await self.scanner.scan(\n                account,\n                await self.broker.get_positions(),\n                self.risk.snapshot(\n                    account, await self.broker.get_positions(), self.status.trades_today\n                ).score,\n                limit=30,\n            )\n''',
        "paper scan and enter signature",
    )
    text = replace_once(
        text,
        '''        now = utc_now()\n        last_exit = self.last_exit_at.get(opportunity.symbol)\n''',
        '''        now = utc_now()\n        market_session = self._market_status()\n        if market_session.regular_close and not opportunity.high_conviction_candidate:\n            minutes_to_close = (market_session.regular_close - now).total_seconds() / 60\n            if minutes_to_close < self.settings.nancy_min_minutes_to_close_for_new_trade:\n                reason = "Too little regular-session time remains for a new non-high-conviction trade"\n                await self._journal_rejection(opportunity, [reason])\n                return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}\n        last_exit = self.last_exit_at.get(opportunity.symbol)\n''',
        "paper late entry gate",
    )
    text = replace_once(
        text,
        '''            elif utc_now() - managed.opened_at > timedelta(hours=6, minutes=20):\n                decision = await self._exit_position(managed, "time_or_end_of_day")\n''',
        '''            elif (\n                utc_now() - managed.opened_at\n                >= timedelta(minutes=self.settings.nancy_stalled_trade_minutes)\n                and managed.max_favorable_excursion\n                < (managed.entry_price - managed.initial_stop_price)\n                * managed.qty\n                * self.settings.nancy_stalled_trade_min_mfe_r\n                and quote.last <= managed.entry_price * (1 + initial_risk_pct * 0.35)\n            ):\n                decision = await self._exit_position(managed, "stalled_trade")\n            elif utc_now() - managed.opened_at > timedelta(hours=6, minutes=20):\n                decision = await self._exit_position(managed, "time_or_end_of_day")\n''',
        "paper stalled trade exit",
    )
    text = replace_once(
        text,
        '''        managed.partial_profit_taken = True\n        managed.stop_price = max(managed.stop_price, managed.entry_price)\n        managed.last_action = "partial_profit"\n''',
        '''        managed.partial_profit_taken = True\n        managed.stop_price = max(managed.stop_price, managed.entry_price)\n        initial_risk = max(managed.entry_price - managed.initial_stop_price, managed.entry_price * 0.005)\n        managed.target_price = round(\n            managed.entry_price + initial_risk * self.settings.nancy_runner_target_r, 2\n        )\n        managed.last_action = "partial_profit_runner_active"\n''',
        "paper runner target",
    )
    path.write_text(text)


patch_replay()
patch_paper()
