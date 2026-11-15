import asyncio
from datetime import timedelta
from math import isclose, isfinite

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.base import MarketDataProvider
from app.config import Settings
from app.domain.enums import (
    DecisionReasonCode,
    JournalDecision,
    NancyState,
    OpportunityLifecycleState,
    OrderSide,
    OrderStatus,
    OrderType,
    PaperSessionState,
)
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.risk import RiskManager, sector_for_symbol
from app.domain.schemas import (
    AccountSnapshot,
    CompositeOpportunity,
    EODReport,
    EquityCurvePoint,
    ManagedPosition,
    Order,
    PaperSessionStatus,
    PerformanceMetrics,
    Position,
    PositionManagementDecision,
    TradeJournalEntry,
    utc_now,
)
from app.persistence.journal import AnalyticsEngine, JournalRepository
from app.services.scanner import MarketScanner


class AutonomousPaperTrader:
    NON_RESUMABLE_HALT_MARKERS = (
        "Daily loss halt",
        "Startup reconciliation failed",
        "Autonomous loop failed closed",
        "Incomplete liquidation",
    )

    def __init__(
        self,
        settings: Settings,
        broker: PaperBroker,
        market_data: MarketDataProvider,
        scanner: MarketScanner,
        risk: RiskManager,
        execution: ExecutionIntelligenceEngine,
        repository: JournalRepository,
        analytics: AnalyticsEngine,
    ) -> None:
        self.settings = settings
        self.broker = broker
        self.market_data = market_data
        self.scanner = scanner
        self.risk = risk
        self.execution = execution
        self.repository = repository
        self.analytics = analytics
        self.status = PaperSessionStatus(
            loop_interval_seconds=settings.nancy_paper_loop_interval_seconds,
            trades_remaining=settings.nancy_max_trades_per_day,
        )
        self.positions: dict[str, ManagedPosition] = {}
        self.journal_cache: dict[str, TradeJournalEntry] = {}
        self._task: asyncio.Task[None] | None = None
        self._tick_lock = asyncio.Lock()

    async def reconcile_on_startup(self) -> None:
        latest = await self.repository.latest_session()
        restored_positions = await self.repository.open_positions()
        if latest:
            self.status = latest.model_copy(deep=True)
            self.status.loop_interval_seconds = self.settings.nancy_paper_loop_interval_seconds
            self.status.trades_remaining = max(
                0, self.settings.nancy_max_trades_per_day - latest.trades_today
            )
            # A process restart must never clear a daily-loss or reconciliation halt.
            if self.status.state != PaperSessionState.HALTED:
                self.status.state = PaperSessionState.STOPPED
            self.status.last_action = "reconciled"

        for managed in restored_positions:
            if any(not isfinite(value) or value <= 0 for value in (
                managed.qty, managed.entry_price, managed.current_price,
            )) or managed.symbol in self.positions:
                self._reconciliation_failure("invalid or duplicate position state")
                return
            self.positions[managed.symbol] = managed
        if latest and latest.broker_state:
            try:
                snapshot = latest.broker_state
                if not (
                    isinstance(snapshot.get("account"), dict)
                    and "cash" in snapshot["account"]
                    and isinstance(snapshot.get("positions"), dict)
                    and isinstance(snapshot.get("orders"), dict)
                    and isinstance(snapshot.get("client_order_ids"), list)
                ):
                    raise ValueError("incomplete broker snapshot")
                self.broker.restore_state(latest.broker_state)
                if not isfinite(self.broker.account.cash) or self.broker.account.cash < 0:
                    raise ValueError("invalid broker cash")
                if not isfinite(self.broker.realized_pnl):
                    raise ValueError("invalid realized P&L")
                if set(self.broker.positions) != set(self.positions):
                    raise ValueError("broker and managed position symbols differ")
                for symbol, managed in self.positions.items():
                    position = self.broker.positions[symbol]
                    if not (
                        isclose(position.qty, managed.qty, abs_tol=1e-6)
                        and isclose(position.avg_entry_price, managed.entry_price, abs_tol=1e-6)
                    ):
                        raise ValueError("broker and managed position quantities or cost differ")
            except (TypeError, ValueError, OverflowError) as exc:
                self._reconciliation_failure(str(exc))
                return
            self.broker.starting_equity = latest.starting_equity
        else:
            # Older sessions saved positions without the broker ledger. Reconstruct
            # conservative cash for display, but require review before resuming a
            # nonempty legacy account because its order/idempotency ledger is lost.
            realized = latest.realized_pnl if latest else 0.0
            starting = latest.starting_equity if latest else self.broker.starting_equity
            self.broker.realized_pnl = realized
            self.broker.account.cash = starting + realized - sum(
                item.qty * item.entry_price for item in self.positions.values()
            )
            self.broker.starting_equity = starting
            self.broker.peak_equity = max(starting, starting + realized)
            if self.positions or (latest and (latest.trades_today or realized)):
                self._reconciliation_failure("legacy session has no complete broker snapshot")
        for managed in self.positions.values():
            self.broker.positions[managed.symbol] = Position(
                symbol=managed.symbol,
                qty=managed.qty,
                avg_entry_price=managed.entry_price,
                market_price=managed.current_price,
                unrealized_pnl=(managed.current_price - managed.entry_price) * managed.qty,
                sector=sector_for_symbol(managed.symbol),
                stop_price=managed.stop_price,
                target_price=managed.target_price,
                trailing_stop_price=managed.trailing_stop_price,
                high_water_mark=managed.high_water_mark,
                low_water_mark=managed.low_water_mark,
                current_management_action=managed.last_action,
                high_conviction=managed.high_conviction,
                setup_type=managed.setup_type,
                journal_id=managed.journal_id,
            )
        if self.settings.nancy_auto_start_paper_session and self.status.state != PaperSessionState.HALTED:
            await self.start()

    def _reconciliation_failure(self, detail: str) -> None:
        self.status.state = PaperSessionState.HALTED
        self.status.risk_events.append(f"Startup reconciliation failed: {detail}")
        self.status.last_action = "halted_reconciliation_failure"

    async def start(self) -> PaperSessionStatus:
        if self.status.state == PaperSessionState.HALTED:
            return self.status
        account = await self.broker.get_account()
        market_session = self._market_status()
        if not self.status.session_id:
            self.status = await self.repository.create_session(account.equity)
            self.status.loop_interval_seconds = self.settings.nancy_paper_loop_interval_seconds
        self.status.state = PaperSessionState.RUNNING
        self.status.started_at = self.status.started_at or utc_now()
        self.status.starting_equity = self.status.starting_equity or account.equity
        self.status.market_session = market_session
        self.status.market_status = market_session.label
        self.status.nancy_state = NancyState.SCANNING if market_session.orders_allowed else NancyState.MARKET_CLOSED
        self.status.last_action = "started"
        await self._save_status(account)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())
        return await self.get_status()

    async def pause(self) -> PaperSessionStatus:
        if self.status.state == PaperSessionState.RUNNING:
            self.status.state = PaperSessionState.PAUSED
            self.status.last_action = "paused"
        await self._stop_loop()
        await self._save_status(await self.broker.get_account())
        return await self.get_status()

    async def resume(self) -> PaperSessionStatus:
        resumable_halt = self.status.state == PaperSessionState.HALTED and not any(
            marker in event
            for marker in self.NON_RESUMABLE_HALT_MARKERS
            for event in self.status.risk_events
        )
        if self.status.state in {PaperSessionState.PAUSED, PaperSessionState.STOPPED} or resumable_halt:
            self.status.state = PaperSessionState.RUNNING
            self.status.last_action = "resumed"
            if resumable_halt:
                self.status.risk_events = [
                    event for event in self.status.risk_events if event != "User emergency halt"
                ]
            if not self.status.session_id:
                return await self.start()
            if self._task is None or self._task.done():
                self._task = asyncio.create_task(self._loop())
        elif self.status.state == PaperSessionState.HALTED:
            self.status.last_action = "resume_blocked"
        await self._save_status(await self.broker.get_account())
        return await self.get_status()

    async def stop(self, generate_report: bool = True) -> EODReport | PaperSessionStatus:
        self.status.state = PaperSessionState.HALTED
        self.status.stopped_at = utc_now()
        self.status.last_action = "stopping"
        pending = "Incomplete liquidation: end-of-session exits pending"
        if self.positions and pending not in self.status.risk_events:
            self.status.risk_events.append(pending)
        await self._stop_loop()
        await self._save_status(await self.broker.get_account())
        await self._exit_all_positions("end_of_session")
        if self.positions:
            self.status.last_action = "liquidation_incomplete"
        else:
            self.status.state = PaperSessionState.STOPPED
            self.status.last_action = "stopped"
            self.status.risk_events = [
                event for event in self.status.risk_events
                if not event.startswith("Incomplete liquidation")
            ]
        account = await self.broker.get_account()
        await self._save_status(account)
        if self.positions:
            return await self.get_status()
        if generate_report and self.status.session_id:
            return await self.generate_eod_report()
        return await self.get_status()

    async def shutdown(self) -> None:
        """Persist the paper account and release the loop without liquidating it."""
        if self.status.state == PaperSessionState.RUNNING:
            self.status.state = PaperSessionState.PAUSED
            self.status.last_action = "paused_for_shutdown"
        await self._stop_loop()
        await self._save_status(await self.broker.get_account())

    async def _stop_loop(self) -> None:
        # Finish any account mutation before cancelling the sleeping loop. This
        # avoids a shutdown between an in-memory fill and its journal write.
        async with self._tick_lock:
            task, self._task = self._task, None
            if task is not None and task is not asyncio.current_task():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    async def emergency_halt(self, reason: str) -> PaperSessionStatus:
        self.status.state = PaperSessionState.HALTED
        self.status.risk_events.append(reason)
        self.status.last_action = "halted"
        await self.broker.cancel_all_orders()
        # Risk evaluation can call this while holding the tick lock. The loop
        # exits immediately after that tick; external halts can cancel sleep now.
        if not self._tick_lock.locked():
            await self._stop_loop()
        await self._save_status(await self.broker.get_account())
        return await self.get_status()

    async def tick(self) -> dict[str, object]:
        async with self._tick_lock:
            return await self._tick()

    async def _tick(self) -> dict[str, object]:
        if self.status.state != PaperSessionState.RUNNING:
            return {"action": "skipped", "reason": f"paper session is {self.status.state}"}
        self.status.last_tick_at = utc_now()
        market_session = self._market_status()
        self.status.market_session = market_session
        self.status.market_status = market_session.label
        self.broker.set_market_open(market_session.orders_allowed)
        account = await self.broker.get_account()
        self.status.nancy_state = NancyState.MANAGING if self.positions else NancyState.SCANNING
        await self._manage_positions()
        account = await self.broker.get_account()
        risk_snapshot = self.risk.snapshot(
            account,
            await self.broker.get_positions(),
            self.status.trades_today,
            self.status.risk_events if self.status.state == PaperSessionState.HALTED else [],
        )
        self.status.drawdown_mode = self.risk.drawdown_mode(account)
        if risk_snapshot.score >= 90 or risk_snapshot.blockers:
            for blocker in risk_snapshot.blockers:
                if blocker not in self.status.risk_events:
                    self.status.risk_events.append(blocker)
            if "Daily hard-loss threshold reached" in risk_snapshot.blockers:
                await self.emergency_halt("Daily loss halt")
        entries = []
        if self.status.state == PaperSessionState.RUNNING and market_session.orders_allowed:
            entries = await self._scan_and_enter(account)
        elif self.status.state == PaperSessionState.RUNNING:
            self.status.nancy_state = NancyState.MARKET_CLOSED
            self.status.last_action = "market_closed_watch"
        account = await self.broker.get_account()
        await self.repository.append_equity(
            self.status.session_id,
            EquityCurvePoint(
                equity=account.equity,
                realized_pnl=account.realized_pnl,
                unrealized_pnl=account.unrealized_pnl,
            ),
        )
        await self._save_status(account)
        return {
            "action": "tick",
            "entries": entries,
            "open_positions": [position.model_dump(mode="json") for position in self.positions.values()],
            "status": (await self.get_status()).model_dump(mode="json"),
        }

    async def get_status(self) -> PaperSessionStatus:
        account = await self.broker.get_account()
        market_session = self._market_status()
        self.status.market_session = market_session
        self.status.market_status = market_session.label
        self.status.open_positions = len(self.positions)
        self.status.realized_pnl = account.realized_pnl
        self.status.unrealized_pnl = account.unrealized_pnl
        self.status.daily_pnl = account.day_pnl
        self.status.trades_remaining = max(
            0, self.settings.nancy_max_trades_per_day - self.status.trades_today
        )
        self.status.paper_trades_used = self.status.trades_today
        self.status.replay_trades_used = 0
        self.status.live_trades_used = 0
        self.status.drawdown_mode = self.risk.drawdown_mode(account)
        if self.status.state == PaperSessionState.HALTED:
            self.status.nancy_state = NancyState.HALTED
        elif self.status.state == PaperSessionState.PAUSED:
            self.status.nancy_state = NancyState.PAUSED
        elif not market_session.orders_allowed:
            self.status.nancy_state = NancyState.MARKET_CLOSED
        return self.status

    async def journal(self, limit: int = 100) -> list[TradeJournalEntry]:
        return await self.repository.list_journal(self.status.session_id, limit)

    async def metrics(self) -> PerformanceMetrics:
        journal = await self.repository.list_journal(self.status.session_id, limit=1000)
        curve = await self.repository.equity_curve(self.status.session_id)
        return self.analytics.metrics(journal, curve)

    async def generate_eod_report(self) -> EODReport:
        if not self.status.session_id:
            account = await self.broker.get_account()
            self.status = await self.repository.create_session(account.equity)
        account = await self.broker.get_account()
        journal = await self.repository.list_journal(self.status.session_id, limit=1000)
        curve = await self.repository.equity_curve(self.status.session_id)
        report = self.analytics.eod_report(
            session_id=self.status.session_id or "unknown",
            starting_equity=self.status.starting_equity,
            ending_equity=account.equity,
            journal=journal,
            equity_curve=curve,
            risk_events=self.status.risk_events,
        )
        return await self.repository.save_eod_report(report)

    async def _loop(self) -> None:
        while self.status.state == PaperSessionState.RUNNING:
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001 - fail closed on unexpected loop errors
                await self.emergency_halt(f"Autonomous loop failed closed: {exc.__class__.__name__}")
                return
            if self.status.state != PaperSessionState.RUNNING:
                return
            await asyncio.sleep(self.status.loop_interval_seconds)

    async def _scan_and_enter(self, account: AccountSnapshot) -> list[dict[str, object]]:
        if self.status.trades_today >= self.settings.nancy_max_trades_per_day:
            return []
        open_symbols = set(self.positions)
        opportunities = await self.scanner.scan(
            account,
            await self.broker.get_positions(),
            self.risk.snapshot(account, await self.broker.get_positions(), self.status.trades_today).score,
            limit=30,
        )
        results: list[dict[str, object]] = []
        for opportunity in opportunities:
            if self.status.trades_today >= self.settings.nancy_max_trades_per_day:
                break
            if opportunity.symbol in open_symbols:
                await self._journal_rejection(opportunity, ["Existing open position already covers symbol"])
                continue
            result = await self._consider_entry(opportunity)
            results.append(result)
            if result.get("action") == "entered":
                open_symbols.add(opportunity.symbol)
        return results

    async def _consider_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:
        self.status.nancy_state = NancyState.EVALUATING
        self.status.last_action = "evaluating"
        if opportunity.data_freshness.stale:
            await self._journal_rejection(opportunity, ["Data stale"])
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": ["Data stale"]}
        self.broker.set_quote(opportunity.quote)
        account = await self.broker.get_account()
        positions = await self.broker.get_positions()
        stop_distance_pct = 0.035 if opportunity.high_conviction_candidate else 0.04
        entry_price = opportunity.quote.ask
        stop_price = round(entry_price * (1 - stop_distance_pct), 2)
        target_price = round(entry_price * (1 + (stop_distance_pct * 2)), 2)
        approval = self.risk.approve_trade(
            account,
            positions,
            opportunity,
            stop_distance_pct,
            self.status.trades_today,
            [],
        )
        journal = self._journal_from_opportunity(
            opportunity,
            approval.approval_reasons,
            approval.reasons,
            entry_price,
            stop_price,
            target_price,
            approval.max_position_value,
            approval.planned_risk,
        )
        if not approval.approved:
            journal.decision = JournalDecision.REJECTED
            await self.repository.append_journal(journal)
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": approval.reasons}

        execution = self.execution.plan_entry(opportunity.quote, opportunity.score)
        if not execution.order_type:
            journal.decision = JournalDecision.REJECTED
            journal.rejection_reasons.append(execution.reason)
            journal.rejection_reason_codes.append(
                DecisionReasonCode.SPREAD_TOO_WIDE
                if "spread" in execution.reason.lower()
                else DecisionReasonCode.EXECUTION_REJECTED
            )
            await self.repository.append_journal(journal)
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [execution.reason]}

        price = execution.limit_price or opportunity.quote.ask
        qty = max(1, int(approval.max_position_value / max(price, 1)))
        self.status.nancy_state = NancyState.ENTERING
        self.status.last_action = "entering"
        order = Order(
            client_order_id=f"{self.status.session_id}:{opportunity.symbol}:{journal.id}",
            symbol=opportunity.symbol,
            side=OrderSide.BUY,
            qty=qty,
            order_type=execution.order_type,
            limit_price=price,
        )
        filled = await self.broker.submit_order(order)
        journal.actual_fill = filled.model_dump(mode="json")
        journal.slippage = filled.slippage
        journal.quantity = filled.filled_qty
        journal.position_value = round((filled.filled_qty or 0) * (filled.filled_avg_price or 0), 2)
        if filled.status in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED} and filled.filled_qty > 0:
            journal.decision = JournalDecision.ENTERED
            journal.lifecycle = [
                OpportunityLifecycleState.SCANNED.value,
                OpportunityLifecycleState.QUALIFIED.value,
                OpportunityLifecycleState.APPROVED.value,
                OpportunityLifecycleState.ORDER_SENT.value,
                (
                    OpportunityLifecycleState.PARTIALLY_FILLED.value
                    if filled.status == OrderStatus.PARTIALLY_FILLED
                    else OpportunityLifecycleState.FILLED.value
                ),
                OpportunityLifecycleState.MANAGING.value,
            ]
            journal.approval_reasons = approval.approval_reasons
            await self.repository.append_journal(journal)
            managed = ManagedPosition(
                journal_id=journal.id,
                symbol=opportunity.symbol,
                qty=filled.filled_qty,
                entry_price=filled.filled_avg_price or price,
                current_price=filled.filled_avg_price or price,
                stop_price=stop_price,
                initial_stop_price=stop_price,
                target_price=target_price,
                trailing_stop_price=stop_price,
                high_water_mark=filled.filled_avg_price or price,
                low_water_mark=filled.filled_avg_price or price,
                setup_type=opportunity.strategy,
                high_conviction=opportunity.high_conviction_candidate,
            )
            self.positions[managed.symbol] = managed
            broker_position = self.broker.positions.get(managed.symbol)
            if broker_position:
                broker_position.sector = sector_for_symbol(managed.symbol)
                broker_position.stop_price = managed.stop_price
                broker_position.target_price = managed.target_price
                broker_position.trailing_stop_price = managed.trailing_stop_price
                broker_position.high_conviction = managed.high_conviction
                broker_position.setup_type = managed.setup_type
                broker_position.journal_id = managed.journal_id
            await self.repository.upsert_position(managed, self.status.session_id)
            self.journal_cache[journal.id] = journal
            self.status.trades_today += 1
            self.status.nancy_state = NancyState.MANAGING
            # Real-time events can enter outside the scheduled tick. Persist the
            # broker ledger here rather than waiting for the next polling cycle.
            await self._save_status(await self.broker.get_account())
            return {"action": "entered", "symbol": opportunity.symbol, "order": filled.model_dump(mode="json")}

        journal.decision = JournalDecision.REJECTED
        journal.lifecycle = [
            OpportunityLifecycleState.SCANNED.value,
            OpportunityLifecycleState.QUALIFIED.value,
            OpportunityLifecycleState.APPROVED.value,
            OpportunityLifecycleState.ORDER_SENT.value,
            OpportunityLifecycleState.REJECTED.value,
        ]
        journal.rejection_reasons.append(filled.rejection_reason or "Paper order was not filled")
        journal.rejection_reason_codes.append(DecisionReasonCode.EXECUTION_REJECTED)
        await self.repository.append_journal(journal)
        await self._save_status(await self.broker.get_account())
        return {"action": "rejected", "symbol": opportunity.symbol, "reasons": journal.rejection_reasons}

    async def _manage_positions(self) -> list[PositionManagementDecision]:
        decisions: list[PositionManagementDecision] = []
        for symbol, managed in list(self.positions.items()):
            quote = await self.market_data.get_quote(symbol)
            self.broker.set_quote(quote)
            managed.current_price = quote.last
            managed.high_water_mark = max(managed.high_water_mark, quote.last)
            managed.low_water_mark = min(managed.low_water_mark, quote.last)
            managed.max_favorable_excursion = max(
                managed.max_favorable_excursion,
                (managed.high_water_mark - managed.entry_price) * managed.qty,
            )
            managed.max_adverse_excursion = min(
                managed.max_adverse_excursion,
                (managed.low_water_mark - managed.entry_price) * managed.qty,
            )
            if quote.last >= managed.entry_price * 1.03:
                managed.stop_price = max(managed.stop_price, managed.entry_price)
            if quote.last >= managed.entry_price * 1.04:
                managed.trailing_stop_price = max(managed.trailing_stop_price, round(managed.high_water_mark * 0.97, 2))

            decision: PositionManagementDecision | None = None
            if quote.last <= managed.stop_price:
                decision = await self._exit_position(managed, "hard_stop")
            elif quote.last <= managed.trailing_stop_price and managed.high_water_mark > managed.entry_price:
                decision = await self._exit_position(managed, "trailing_stop")
            elif quote.last >= managed.target_price:
                if managed.qty >= 2 and not managed.partial_profit_taken:
                    decision = await self._partial_profit(managed)
                else:
                    decision = await self._exit_position(managed, "target")
            elif utc_now() - managed.opened_at > timedelta(hours=6, minutes=20):
                decision = await self._exit_position(managed, "time_or_end_of_day")
            elif (
                quote.last >= managed.entry_price * 1.05
                and not managed.high_conviction
                and managed.pyramid_count == 0
                and quote.relative_volume >= 1.5
            ):
                decision = await self._pyramid(managed, quote.last)
            else:
                managed.last_action = "monitor"
                await self.repository.upsert_position(managed, self.status.session_id)

            if decision:
                decisions.append(decision)
        return decisions

    async def _partial_profit(self, managed: ManagedPosition) -> PositionManagementDecision:
        qty = max(1, managed.qty // 2)
        return await self._sell_position(managed, "partial_profit", min(qty, managed.qty))

    async def _pyramid(self, managed: ManagedPosition, reference_price: float) -> PositionManagementDecision:
        account = await self.broker.get_account()
        risk_snapshot = self.risk.snapshot(account, await self.broker.get_positions(), self.status.trades_today)
        if risk_snapshot.score >= 50:
            managed.last_action = "pyramid_rejected_risk"
            await self.repository.upsert_position(managed, self.status.session_id)
            return PositionManagementDecision(
                symbol=managed.symbol,
                action="pyramid_rejected",
                reason="Risk Meter did not allow adding to winner",
            )
        add_value = min(account.buying_power, account.equity * 0.12)
        qty = int(add_value / max(reference_price, 1))
        if qty <= 0:
            return PositionManagementDecision(symbol=managed.symbol, action="pyramid_rejected", reason="No buying power")
        order = await self.broker.submit_order(
            Order(symbol=managed.symbol, side=OrderSide.BUY, qty=qty, order_type=OrderType.MARKET)
        )
        if order.status not in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED}:
            return PositionManagementDecision(symbol=managed.symbol, action="pyramid_rejected", reason=order.rejection_reason or "No fill")
        previous_qty = managed.qty
        managed.qty += order.filled_qty
        managed.entry_price = (
            managed.entry_price * previous_qty
            + (order.filled_avg_price or reference_price) * order.filled_qty
        ) / managed.qty
        managed.pyramid_count += 1
        managed.last_action = "pyramided_winner"
        await self.repository.upsert_position(managed, self.status.session_id)
        journal = await self._load_journal(managed.journal_id)
        if journal:
            journal.quantity += order.filled_qty
            journal.position_value = round(
                journal.position_value + order.filled_qty * (order.filled_avg_price or reference_price),
                2,
            )
        await self._append_management_action(managed, "pyramided_winner", "Winner confirmed with relative volume; added within risk capacity", order)
        await self._save_status(await self.broker.get_account())
        return PositionManagementDecision(
            symbol=managed.symbol,
            action="pyramided_winner",
            reason="Winner confirmed and risk capacity remained acceptable",
            qty=order.filled_qty,
            order=order,
            price=order.filled_avg_price,
        )

    async def _exit_position(self, managed: ManagedPosition, reason: str) -> PositionManagementDecision:
        return await self._sell_position(managed, reason, managed.qty)

    async def _sell_position(
        self, managed: ManagedPosition, reason: str, qty: float,
    ) -> PositionManagementDecision:
        order = await self.broker.submit_order(
            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=qty, order_type=OrderType.MARKET)
        )
        if order.status not in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED} or order.filled_qty <= 0:
            action = "partial_profit_rejected" if reason == "partial_profit" else "exit_rejected"
            managed.last_action = action
            await self.repository.upsert_position(managed, self.status.session_id)
            await self._append_management_action(
                managed, action, order.rejection_reason or "Paper sale was not filled", order,
            )
            await self._save_status(await self.broker.get_account())
            return PositionManagementDecision(
                symbol=managed.symbol, action=action,
                reason=order.rejection_reason or "Paper sale was not filled", order=order,
            )

        exit_price = order.filled_avg_price or managed.current_price
        realized = (exit_price - managed.entry_price) * order.filled_qty
        managed.qty = max(0.0, round(managed.qty - order.filled_qty, 6))
        managed.current_price = exit_price
        managed.last_action = reason
        closed = managed.qty <= 0
        if reason == "partial_profit":
            managed.partial_profit_taken = True
            managed.stop_price = max(managed.stop_price, managed.entry_price)
        action = "exit" if closed else "partial_profit" if reason == "partial_profit" else "exit_partial"
        journal = await self._load_journal(managed.journal_id)
        if journal:
            journal.decision = JournalDecision.EXITED if closed else JournalDecision.MANAGED
            journal.realized_pnl = round(journal.realized_pnl + realized, 2)
            journal.pnl_pct = round(journal.realized_pnl / journal.position_value, 4) if journal.position_value else 0.0
            if closed:
                journal.exit = {
                    "reason": reason, "order": order.model_dump(mode="json"), "price": exit_price,
                    "timestamp": utc_now().isoformat(),
                }
            journal.max_favorable_excursion = round(managed.max_favorable_excursion, 2)
            journal.max_adverse_excursion = round(managed.max_adverse_excursion, 2)
            journal.holding_time_seconds = (utc_now() - managed.opened_at).total_seconds()
            management_action = {
                "action": action, "reason": reason,
                "realized_pnl": round(realized, 2), "timestamp": utc_now().isoformat(),
            }
            # The final fill lives in journal.exit. Include only intermediate
            # fills here so performance accounting counts every order once.
            if not closed:
                management_action["order"] = order.model_dump(mode="json")
            journal.management_actions.append(management_action)
            await self.repository.update_journal(journal)
        if closed:
            await self.repository.close_position(managed)
            self.positions.pop(managed.symbol, None)
        else:
            await self.repository.upsert_position(managed, self.status.session_id)
        await self._save_status(await self.broker.get_account())
        return PositionManagementDecision(
            symbol=managed.symbol,
            action=action,
            reason=reason,
            qty=order.filled_qty,
            order=order,
            price=exit_price,
        )

    async def _exit_all_positions(self, reason: str) -> None:
        for managed in list(self.positions.values()):
            await self._exit_position(managed, reason)

    async def _append_management_action(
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

    async def _load_journal(self, journal_id: str) -> TradeJournalEntry | None:
        if journal_id in self.journal_cache:
            return self.journal_cache[journal_id]
        entries = await self.repository.list_journal(self.status.session_id, limit=1000)
        for entry in entries:
            if entry.id == journal_id:
                self.journal_cache[journal_id] = entry
                return entry
        return None

    async def _journal_rejection(self, opportunity: CompositeOpportunity, reasons: list[str]) -> None:
        journal = self._journal_from_opportunity(opportunity, [], reasons, opportunity.quote.ask, None, None, 0, 0)
        journal.decision = JournalDecision.REJECTED
        journal.lifecycle = [OpportunityLifecycleState.SCANNED.value, OpportunityLifecycleState.REJECTED.value]
        await self.repository.append_journal(journal)

    def _journal_from_opportunity(
        self,
        opportunity: CompositeOpportunity,
        approval_reasons: list[str],
        rejection_reasons: list[str],
        entry_price: float,
        stop_price: float | None,
        target_price: float | None,
        position_value: float,
        risk_amount: float,
    ) -> TradeJournalEntry:
        reward = (target_price - entry_price) if target_price else 0
        risk = (entry_price - stop_price) if stop_price else 0
        return TradeJournalEntry(
            session_id=self.status.session_id,
            ticker=opportunity.symbol,
            side=opportunity.direction.value,
            setup_type=opportunity.strategy,
            trend_result={"score": opportunity.trend_score},
            chart_result={"score": opportunity.chart_score},
            opportunity_score=opportunity.score,
            confidence=opportunity.confidence,
            high_conviction=opportunity.high_conviction_candidate,
            entry_proposal={"price": entry_price, "quote": opportunity.quote.model_dump(mode="json")},
            quantity=0,
            position_value=position_value,
            portfolio_exposure=0,
            stop=stop_price,
            targets=[target_price] if target_price else [],
            risk_amount=risk_amount,
            estimated_reward_risk=round(reward / risk, 2) if risk > 0 else 0,
            spread=opportunity.quote.spread,
            approval_reasons=approval_reasons,
            rejection_reasons=rejection_reasons,
            approval_reason_codes=[DecisionReasonCode.APPROVED] if approval_reasons else [],
            rejection_reason_codes=self._reason_codes_for(opportunity, rejection_reasons),
            lifecycle=[state.value for state in opportunity.lifecycle],
            scanner_context={
                "detected_strategies": opportunity.detected_strategies,
                "raw_strategy_signals": [signal.model_dump(mode="json") for signal in opportunity.raw_strategy_signals],
                "confirming_signals": [signal.model_dump(mode="json") for signal in opportunity.confirming_signals],
                "conflicting_signals": [signal.model_dump(mode="json") for signal in opportunity.conflicting_signals],
                "independent_confirmation_count": opportunity.independent_confirmation_count,
                "data_freshness": opportunity.data_freshness.model_dump(mode="json"),
                "freshness_by_feed": {
                    feed: freshness.model_dump(mode="json")
                    for feed, freshness in opportunity.freshness_by_feed.items()
                },
                "score_breakdown": opportunity.opportunity_score_breakdown.model_dump(mode="json"),
                "approval_status": opportunity.approval_status,
            },
        )

    async def _save_status(self, account: AccountSnapshot) -> None:
        self.status.realized_pnl = account.realized_pnl
        self.status.unrealized_pnl = account.unrealized_pnl
        self.status.daily_pnl = account.day_pnl
        self.status.broker_state = self.broker.snapshot_state()
        await self.repository.update_session(self.status, account.equity)

    def _market_status(self):
        market_clock = getattr(self.scanner, "market_clock", None)
        if market_clock:
            return market_clock.status()
        return self.status.market_session

    def _reason_codes_for(
        self, opportunity: CompositeOpportunity, reasons: list[str]
    ) -> list[DecisionReasonCode]:
        codes = list(opportunity.rejection_reason_codes)
        for reason in reasons:
            lowered = reason.lower()
            if "data stale" in lowered and DecisionReasonCode.DATA_STALE not in codes:
                codes.append(DecisionReasonCode.DATA_STALE)
            elif "signal conflict" in lowered and DecisionReasonCode.CONFLICTING_SIGNALS not in codes:
                codes.append(DecisionReasonCode.CONFLICTING_SIGNALS)
            elif "maximum trades/day" in lowered and DecisionReasonCode.MAX_DAILY_TRADES not in codes:
                codes.append(DecisionReasonCode.MAX_DAILY_TRADES)
            elif "sector" in lowered and DecisionReasonCode.CORRELATED_EXPOSURE not in codes:
                codes.append(DecisionReasonCode.CORRELATED_EXPOSURE)
            elif "risk meter" in lowered and DecisionReasonCode.RISK_TOO_HIGH not in codes:
                codes.append(DecisionReasonCode.RISK_TOO_HIGH)
            elif "opportunity score" in lowered and DecisionReasonCode.OPPORTUNITY_TOO_LOW not in codes:
                codes.append(DecisionReasonCode.OPPORTUNITY_TOO_LOW)
        return codes
