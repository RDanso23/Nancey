import asyncio
from datetime import timedelta
from math import isfinite
from zoneinfo import ZoneInfo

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
    SignalDirection,
)
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.performance import completed_trade_ledger, reconcile_completed_trade_ledger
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
)
from app.persistence.journal import AnalyticsEngine, JournalRepository
from app.services.scanner import MarketScanner
from app.services.serialization import TaskRLock, serialized


class AutonomousPaperTrader:
    NON_RESUMABLE_HALT_MARKERS = (
        "Daily loss halt",
        "Startup reconciliation failed",
        "Autonomous loop failed closed",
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
        auto_loop: bool = True,
    ) -> None:
        self.settings = settings
        self.broker = broker
        self.market_data = market_data
        self.scanner = scanner
        self.risk = risk
        self.execution = execution
        self.repository = repository
        self.analytics = analytics
        self.auto_loop = auto_loop
        self.now = broker.now_provider
        self.status = PaperSessionStatus(
            loop_interval_seconds=settings.nancy_paper_loop_interval_seconds,
            trades_remaining=settings.nancy_max_trades_per_day,
        )
        self.positions: dict[str, ManagedPosition] = {}
        self.journal_cache: dict[str, TradeJournalEntry] = {}
        self._task: asyncio.Task[None] | None = None
        self._state_lock = TaskRLock()
        self.system_blockers = list
        self.strategy_policy = None
        self.entry_schedule = None
        self.event_sink = None
        self.execution_check = None
        self.require_real_data = settings.nancy_paper_broker == "alpaca"

    async def reconcile_on_startup(self) -> None:
        latest = await self.repository.latest_session()
        restored_positions = await self.repository.open_positions()
        if latest:
            self.status = latest.model_copy(deep=True)
            if latest.broker_kind != self.settings.nancy_paper_broker:
                self.status.state = PaperSessionState.HALTED
                self.status.halt_latched = True
                self.status.risk_events.append("Startup reconciliation failed: broker mode changed")
                return
            if self.status.broker_state:
                self.broker.restore_state(self.status.broker_state)
            else:
                self.status.state = PaperSessionState.HALTED
                self.status.halt_latched = True
                self.status.risk_events.append(
                    "Startup reconciliation failed: missing persisted account state"
                )
            if self.status.halt_latched or latest.state == PaperSessionState.HALTED:
                self.status.state = PaperSessionState.HALTED
                self.status.halt_latched = True
            elif latest.state == PaperSessionState.PAUSED:
                self.status.state = PaperSessionState.PAUSED
            else:
                self.status.state = PaperSessionState.STOPPED
            self.status.last_action = "reconciled"

        for managed in restored_positions:
            if managed.qty <= 0 or managed.entry_price <= 0:
                self.status.state = PaperSessionState.HALTED
                self.status.risk_events.append(
                    "Startup reconciliation failed: invalid position state"
                )
                self.status.last_action = "halted_reconciliation_failure"
                return
            self.positions[managed.symbol] = managed
            cached = self.broker.positions.get(managed.symbol)
            if (
                latest
                and self.status.broker_state
                and (
                    cached is None
                    or abs(cached.qty - managed.qty) > 1e-6
                    or abs(cached.avg_entry_price - managed.entry_price) > 0.01
                )
            ):
                self.status.state = PaperSessionState.HALTED
                self.status.halt_latched = True
                self.status.risk_events.append("Startup reconciliation failed: position mismatch")
                return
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
        journal = (
            await self.repository.list_journal(self.status.session_id, limit=10000)
            if latest
            else []
        )
        if any(
            entry.decision == JournalDecision.APPROVED
            or any(
                action.get("action") == "execution_intent"
                or (action.get("action") == "execution_confirmed" and not action.get("consumed"))
                for action in entry.management_actions
            )
            for entry in journal
        ):
            self.status.state = PaperSessionState.HALTED
            self.status.halt_latched = True
            self.status.risk_events.append(
                "Startup reconciliation failed: unresolved execution intent"
            )
        if set(self.broker.positions) != set(self.positions):
            self.status.state = PaperSessionState.HALTED
            self.status.halt_latched = True
            self.status.risk_events.append(
                "Startup reconciliation failed: unmanaged broker position"
            )

    @serialized
    async def start(self) -> PaperSessionStatus:
        if self.status.state == PaperSessionState.HALTED:
            return self.status
        account = await self.broker.get_account()
        if self.status.broker_state:
            expected_account = self.status.broker_state.get("account", {}).get("account_id")
            if expected_account and account.account_id != expected_account:
                return await self.emergency_halt(
                    "Startup reconciliation failed: broker account changed"
                )
        market_session = self._market_status()
        if not self.status.session_id:
            self.status = await self.repository.create_session(account.equity)
            self.status.loop_interval_seconds = self.settings.nancy_paper_loop_interval_seconds
        self.status.trading_date = self.status.trading_date or self._today()
        self.status.broker_kind = self.settings.nancy_paper_broker
        self.status.state = PaperSessionState.RUNNING
        self.status.started_at = self.status.started_at or self.now()
        self.status.starting_equity = self.status.starting_equity or account.equity
        self.status.market_session = market_session
        self.status.market_status = market_session.label
        self.status.nancy_state = (
            NancyState.SCANNING if market_session.orders_allowed else NancyState.MARKET_CLOSED
        )
        self.status.last_action = "started"
        await self._save_status(account)
        if self.auto_loop and (self._task is None or self._task.done()):
            self._task = asyncio.create_task(self._loop())
        return await self.get_status()

    @serialized
    async def pause(self) -> PaperSessionStatus:
        if self.status.state == PaperSessionState.RUNNING:
            self.status.state = PaperSessionState.PAUSED
            self.status.last_action = "paused"
        await self._save_status(await self.broker.get_account())
        return await self.get_status()

    @serialized
    async def resume(self) -> PaperSessionStatus:
        resumable_halt = self.status.state == PaperSessionState.HALTED and not any(
            marker in event
            for marker in self.NON_RESUMABLE_HALT_MARKERS
            for event in self.status.risk_events
        )
        if (
            self.status.state in {PaperSessionState.PAUSED, PaperSessionState.STOPPED}
            or resumable_halt
        ):
            self.status.halt_latched = False
            self.status.entry_blockers = [
                blocker
                for blocker in self.status.entry_blockers
                if blocker != "User risk reduction active"
            ]
            self.status.state = PaperSessionState.RUNNING
            self.status.last_action = "resumed"
            if resumable_halt:
                self.status.risk_events = [
                    event for event in self.status.risk_events if event != "User emergency halt"
                ]
            if self.auto_loop and (self._task is None or self._task.done()):
                self._task = asyncio.create_task(self._loop())
        elif self.status.state == PaperSessionState.HALTED:
            self.status.last_action = "resume_blocked"
        await self._save_status(await self.broker.get_account())
        return await self.get_status()

    @serialized
    async def stop(self, generate_report: bool = True) -> EODReport | PaperSessionStatus:
        self.status.state = PaperSessionState.STOPPED
        self.status.stopped_at = self.now()
        self.status.last_action = "stopped"
        await self._exit_all_positions("end_of_session")
        account = await self.broker.get_account()
        await self._save_status(account)
        if generate_report and self.status.session_id:
            return await self.generate_eod_report()
        return await self.get_status()

    @serialized
    async def emergency_halt(self, reason: str) -> PaperSessionStatus:
        self.status.state = PaperSessionState.HALTED
        self.status.halt_latched = True
        self.status.risk_events.append(reason)
        self.status.last_action = "halted"
        # Persist the latch before any broker call that can fail.
        await self._save_status(self.broker.account)
        try:
            await self.broker.cancel_all_orders()
        finally:
            await self._save_status(self.broker.account)
        return self.status

    @serialized
    async def tick(self) -> dict[str, object]:
        if self.status.state == PaperSessionState.PAUSED and self.positions:
            market = self._market_status()
            self.broker.set_market_open(market.orders_allowed)
            if market.orders_allowed:
                if self._end_due(market):
                    await self._exit_all_positions("paused_end_of_day")
                else:
                    await self._manage_positions()
            await self._save_status(await self.broker.get_account())
            return {
                "action": "paused_management",
                "reason": "Entries paused; protective exits remain active",
            }
        if self.status.state != PaperSessionState.RUNNING:
            return {"action": "skipped", "reason": f"paper session is {self.status.state}"}
        self.status.last_tick_at = self.now()
        market_session = self._market_status()
        self.status.market_session = market_session
        self.status.market_status = market_session.label
        self.broker.set_market_open(market_session.orders_allowed)
        account = await self.broker.get_account()
        if self.status.trading_date != self._today() and market_session.orders_allowed:
            if self.positions:
                await self.emergency_halt(
                    "Startup reconciliation failed: unplanned overnight positions"
                )
                return {
                    "action": "halted",
                    "reason": "Unplanned overnight exposure requires recovery",
                }
            blockers = self.status.entry_blockers
            self.status = await self.repository.create_session(account.equity)
            self.status.state = PaperSessionState.RUNNING
            self.status.loop_interval_seconds = self.settings.nancy_paper_loop_interval_seconds
            self.status.entry_blockers = blockers
            self.status.broker_kind = self.settings.nancy_paper_broker
            self.journal_cache.clear()
            self.status.trading_date = self._today()
            self.status.trades_today = 0
            self.broker.day_start_equity = account.equity
            account = await self.broker.get_account()
        self.status.nancy_state = NancyState.MANAGING if self.positions else NancyState.SCANNING
        if market_session.orders_allowed:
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
            if any(
                "halt" in blocker.lower() or "hard" in blocker.lower()
                for blocker in risk_snapshot.blockers
            ):
                await self.emergency_halt("Daily loss halt: " + ", ".join(risk_snapshot.blockers))
        _, daily_limit = self._profile()
        if account.day_pnl <= -self.broker.day_start_equity * daily_limit:
            await self.emergency_halt("Daily loss halt: autonomous profile limit reached")
        end_due = self._end_due(market_session)
        if end_due and market_session.orders_allowed:
            await self._exit_all_positions("scheduled_end_of_day")
        entries = []
        if (
            self.status.state == PaperSessionState.RUNNING
            and market_session.orders_allowed
            and not end_due
        ):
            entries = await self._scan_and_enter(account)
        elif end_due:
            self.status.last_action = "end_of_day_entries_blocked"
        elif self.status.state == PaperSessionState.RUNNING:
            self.status.nancy_state = NancyState.MARKET_CLOSED
            self.status.last_action = "market_closed_watch"
        account = await self.broker.get_account()
        await self.repository.append_equity(
            self.status.session_id,
            EquityCurvePoint(
                timestamp=self.now(),
                equity=account.equity,
                realized_pnl=account.realized_pnl,
                unrealized_pnl=account.unrealized_pnl,
            ),
        )
        await self._save_status(account)
        return {
            "action": "tick",
            "entries": entries,
            "open_positions": [
                position.model_dump(mode="json") for position in self.positions.values()
            ],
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
        report.performance_reconciliation = reconcile_completed_trade_ledger(
            completed_trade_ledger(journal),
            starting_equity=self.status.starting_equity,
            ending_equity=account.equity,
            unrealized_pnl=account.unrealized_pnl,
        )
        if not report.performance_reconciliation.reconciled:
            report.risk_limit_events.append(
                "PERFORMANCE_UNRECONCILED: open partial executions or ledger mismatch; not validated performance"
            )
        return await self.repository.save_eod_report(report)

    async def _loop(self) -> None:
        while self.status.state == PaperSessionState.RUNNING or (
            self.status.state == PaperSessionState.PAUSED and self.positions
        ):
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001 - fail closed on unexpected loop errors
                await self.emergency_halt(
                    f"Autonomous loop failed closed: {exc.__class__.__name__}"
                )
                return
            await asyncio.sleep(self.status.loop_interval_seconds)

    async def shutdown(self):
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        await self._save_status(self.broker.account)

    async def _scan_and_enter(self, account: AccountSnapshot) -> list[dict[str, object]]:
        if self.status.trades_today >= self.settings.nancy_max_trades_per_day:
            return []
        open_symbols = set(self.positions)
        opportunities = await self.scanner.scan(
            account,
            await self.broker.get_positions(),
            self.risk.snapshot(
                account, await self.broker.get_positions(), self.status.trades_today
            ).score,
            limit=30,
        )
        results: list[dict[str, object]] = []
        for opportunity in opportunities:
            if self.status.trades_today >= self.settings.nancy_max_trades_per_day:
                break
            if opportunity.symbol in open_symbols:
                await self._journal_rejection(
                    opportunity, ["Existing open position already covers symbol"]
                )
                continue
            result = await self._consider_entry(opportunity)
            results.append(result)
            if result.get("action") == "entered":
                open_symbols.add(opportunity.symbol)
        return results

    @serialized
    async def _consider_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:
        reasons = self._entry_rejections(opportunity)
        if self.strategy_policy:
            policy_reason = await self.strategy_policy(opportunity)
            if policy_reason:
                reasons.append(policy_reason)
        if reasons:
            await self._journal_rejection(opportunity, reasons)
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": reasons}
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
            [*self.system_blockers(), *self.status.entry_blockers],
        )
        risk_pct, _ = self._profile()
        if opportunity.high_conviction_candidate:
            risk_pct = min(0.0075, risk_pct * 1.5)
        open_risk = sum(
            p.qty * max(0, p.market_price - (p.stop_price or p.avg_entry_price * 0.96))
            for p in positions
        )
        risk_capacity = max(
            0, account.equity * self.settings.nancy_max_portfolio_stop_risk_pct - open_risk
        )
        approval.max_position_value = min(
            approval.max_position_value,
            account.equity * risk_pct / stop_distance_pct,
            risk_capacity / stop_distance_pct,
        )
        approval.planned_risk = approval.max_position_value * stop_distance_pct
        if approval.max_position_value < entry_price:
            approval.approved = False
            approval.reasons.append("Insufficient bounded risk/buying power for one share")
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
            return {
                "action": "rejected",
                "symbol": opportunity.symbol,
                "reasons": [execution.reason],
            }

        price = execution.limit_price or opportunity.quote.ask
        qty = int(approval.max_position_value / max(price, 1))
        self.status.nancy_state = NancyState.ENTERING
        self.status.last_action = "entering"
        order = Order(
            client_order_id=f"nancy-{journal.id}",
            symbol=opportunity.symbol,
            side=OrderSide.BUY,
            qty=qty,
            order_type=execution.order_type,
            limit_price=price,
            extended_hours=self._market_status().session.value != "regular",
        )
        journal.decision = JournalDecision.APPROVED
        journal.entry_proposal["order"] = order.model_dump(mode="json")
        await self.repository.append_journal(journal)
        self.journal_cache[journal.id] = journal
        await self._save_status(account)
        if self.execution_check:
            await self.execution_check()
        filled = await self.broker.submit_order(order)
        if filled.status in {
            OrderStatus.ACCEPTED,
            OrderStatus.SUBMITTED,
            OrderStatus.PARTIALLY_FILLED,
        }:
            await self.broker.cancel_order(filled.id)
            # Local partial fills are final after remainder cancellation; remote adapter
            # only returns terminal status after independently confirming cancellation.
        await self._save_status(await self.broker.get_account())
        journal.actual_fill = filled.model_dump(mode="json")
        journal.slippage = filled.slippage
        journal.quantity = filled.filled_qty
        journal.position_value = round((filled.filled_qty or 0) * (filled.filled_avg_price or 0), 2)
        if filled.filled_qty > 0:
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
            await self.repository.update_journal(journal)
            managed = ManagedPosition(
                opened_at=filled.filled_at or self.now(),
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
            await self._save_status(await self.broker.get_account())
            if self.event_sink:
                await self.event_sink(
                    "ENTRY_FILLED",
                    f"Paper entry filled: {managed.symbol}",
                    qty=managed.qty,
                    journal_id=journal.id,
                )
            self.status.nancy_state = NancyState.MANAGING
            return {
                "action": "entered",
                "symbol": opportunity.symbol,
                "order": filled.model_dump(mode="json"),
            }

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
        await self.repository.update_journal(journal)
        return {
            "action": "rejected",
            "symbol": opportunity.symbol,
            "reasons": journal.rejection_reasons,
        }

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
                managed.trailing_stop_price = max(
                    managed.trailing_stop_price, round(managed.high_water_mark * 0.97, 2)
                )

            decision: PositionManagementDecision | None = None
            if quote.last <= managed.stop_price:
                decision = await self._exit_position(managed, "hard_stop")
            elif (
                quote.last <= managed.trailing_stop_price
                and managed.high_water_mark > managed.entry_price
            ):
                decision = await self._exit_position(managed, "trailing_stop")
            elif quote.last >= managed.target_price:
                if managed.qty >= 2 and not managed.partial_profit_taken:
                    decision = await self._partial_profit(managed)
                else:
                    decision = await self._exit_position(managed, "target")
            elif self.now() - managed.opened_at > timedelta(hours=6, minutes=20):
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

    @serialized
    async def _partial_profit(self, managed: ManagedPosition) -> PositionManagementDecision:
        if managed.qty <= 1:
            return await self._exit_position(managed, "target")
        qty = max(1, managed.qty // 2)
        order = await self._management_order(managed, "partial_profit", OrderSide.SELL, qty)
        if order.filled_qty <= 0:
            return PositionManagementDecision(
                symbol=managed.symbol,
                action="exit_unfilled",
                reason=order.rejection_reason or "No exit fill",
                order=order,
            )
        realized = (order.filled_avg_price - managed.entry_price) * order.filled_qty
        journal = await self._load_journal(managed.journal_id)
        if journal:
            journal.realized_pnl += realized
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
        )
        return PositionManagementDecision(
            symbol=managed.symbol,
            action="partial_profit",
            reason="Target reached; took partial and protected gains",
            qty=order.filled_qty,
            order=order,
            price=order.filled_avg_price,
        )

    @serialized
    async def _pyramid(
        self, managed: ManagedPosition, reference_price: float
    ) -> PositionManagementDecision:
        journal = await self._load_journal(managed.journal_id)
        if (
            self.status.state != PaperSessionState.RUNNING
            or self.status.halt_latched
            or self.system_blockers()
            or self.status.entry_blockers
            or not journal
            or self.status.trades_today >= min(4, self.settings.nancy_max_trades_per_day)
            or reference_price < managed.entry_price * 1.05
            or self.risk.drawdown_mode(await self.broker.get_account()).value != "normal"
        ):
            return PositionManagementDecision(
                symbol=managed.symbol,
                action="pyramid_rejected",
                reason="Pyramid admission/risk controls blocked addition",
            )
        opportunities = await self.scanner.scan(
            await self.broker.get_account(), await self.broker.get_positions(), 0, limit=30
        )
        opportunity = next((item for item in opportunities if item.symbol == managed.symbol), None)
        if opportunity is None or self._entry_rejections(opportunity, allow_existing=True):
            return PositionManagementDecision(
                symbol=managed.symbol,
                action="pyramid_rejected",
                reason="Winner lacks independently qualifying current evidence",
            )
        approval = self.risk.approve_trade(
            await self.broker.get_account(),
            await self.broker.get_positions(),
            opportunity,
            max(0.01, (reference_price - managed.stop_price) / reference_price),
            self.status.trades_today,
            self.system_blockers(),
        )
        if not approval.approved:
            return PositionManagementDecision(
                symbol=managed.symbol, action="pyramid_rejected", reason="; ".join(approval.reasons)
            )
        account = await self.broker.get_account()
        risk_snapshot = self.risk.snapshot(
            account, await self.broker.get_positions(), self.status.trades_today
        )
        if risk_snapshot.score >= 50:
            managed.last_action = "pyramid_rejected_risk"
            await self.repository.upsert_position(managed, self.status.session_id)
            return PositionManagementDecision(
                symbol=managed.symbol,
                action="pyramid_rejected",
                reason="Risk Meter did not allow adding to winner",
            )
        risk_pct, _ = self._profile()
        positions = await self.broker.get_positions()
        open_risk = sum(
            p.qty * max(0, p.market_price - (p.stop_price or p.avg_entry_price * 0.96))
            for p in positions
        )
        capacity = max(
            0, account.equity * self.settings.nancy_max_portfolio_stop_risk_pct - open_risk
        )
        concentration = (
            self.settings.nancy_max_high_conviction_exposure_pct
            if managed.high_conviction
            else self.settings.nancy_max_position_concentration_pct
        )
        add_value = min(
            account.buying_power,
            account.equity * 0.12,
            approval.max_position_value,
            max(0, account.equity * concentration - managed.qty * reference_price),
            min(account.equity * risk_pct, capacity)
            / max(0.01, (reference_price - managed.stop_price) / reference_price),
        )
        qty = int(add_value / max(reference_price, 1))
        if qty <= 0:
            return PositionManagementDecision(
                symbol=managed.symbol, action="pyramid_rejected", reason="No buying power"
            )
        order = await self._management_order(managed, "pyramided_winner", OrderSide.BUY, qty)
        if order.filled_qty <= 0:
            return PositionManagementDecision(
                symbol=managed.symbol,
                action="pyramid_rejected",
                reason=order.rejection_reason or "No fill",
            )
        managed.entry_price = (
            managed.entry_price * managed.qty + order.filled_avg_price * order.filled_qty
        ) / (managed.qty + order.filled_qty)
        managed.qty += order.filled_qty
        self.status.trades_today += 1
        managed.pyramid_count += 1
        managed.last_action = "pyramided_winner"
        await self.repository.upsert_position(managed, self.status.session_id)
        await self._append_management_action(
            managed,
            "pyramided_winner",
            "Winner confirmed with relative volume; added within risk capacity",
            order,
        )
        return PositionManagementDecision(
            symbol=managed.symbol,
            action="pyramided_winner",
            reason="Winner confirmed and risk capacity remained acceptable",
            qty=order.filled_qty,
            order=order,
            price=order.filled_avg_price,
        )

    @serialized
    async def _exit_position(
        self, managed: ManagedPosition, reason: str
    ) -> PositionManagementDecision:
        order = await self._management_order(managed, reason, OrderSide.SELL, managed.qty)
        if order.filled_qty <= 0:
            managed.last_action = "exit_unfilled"
            await self.repository.upsert_position(managed, self.status.session_id)
            return PositionManagementDecision(
                symbol=managed.symbol,
                action="exit_unfilled",
                reason=order.rejection_reason or "Exit not filled",
                order=order,
            )
        exit_price = order.filled_avg_price or managed.current_price
        realized = (exit_price - managed.entry_price) * order.filled_qty
        managed.current_price = exit_price
        managed.last_action = reason
        managed.qty = max(0, managed.qty - order.filled_qty)
        journal = await self._load_journal(managed.journal_id)
        if journal:
            journal.decision = (
                JournalDecision.EXITED if managed.qty == 0 else JournalDecision.MANAGED
            )
            journal.realized_pnl += realized
            journal.pnl_pct = journal.realized_pnl / max(journal.position_value, 1)
            if managed.qty == 0:
                journal.exit = {
                    "reason": reason,
                    "order": order.model_dump(mode="json"),
                    "price": exit_price,
                }
            journal.max_favorable_excursion = round(managed.max_favorable_excursion, 2)
            journal.max_adverse_excursion = round(managed.max_adverse_excursion, 2)
            journal.holding_time_seconds = (self.now() - managed.opened_at).total_seconds()
            if managed.qty > 0:
                journal.management_actions.append(
                    {
                        "action": reason,
                        "order": order.model_dump(mode="json"),
                        "timestamp": self.now().isoformat(),
                    }
                )
            self._consume_execution(journal)
            await self.repository.update_journal(journal)
        if managed.qty == 0:
            await self.repository.close_position(managed)
            self.positions.pop(managed.symbol, None)
        else:
            await self.repository.upsert_position(managed, self.status.session_id)
        await self._save_status(await self.broker.get_account())
        if self.event_sink:
            await self.event_sink(
                "EXIT_FILLED",
                f"Paper exit filled: {managed.symbol} ({reason})",
                qty=order.filled_qty,
                journal_id=managed.journal_id,
                complete=managed.qty == 0,
            )
        return PositionManagementDecision(
            symbol=managed.symbol,
            action="exit",
            reason=reason,
            qty=order.filled_qty,
            order=order,
            price=exit_price,
        )

    @serialized
    async def _exit_all_positions(self, reason: str) -> None:
        for managed in list(self.positions.values()):
            self.broker.set_quote(await self.market_data.get_quote(managed.symbol))
            await self._exit_position(managed, reason)

    async def _management_order(self, managed, action, side, qty):
        if not self._market_status().orders_allowed:
            return Order(
                symbol=managed.symbol,
                side=side,
                qty=qty,
                status=OrderStatus.REJECTED,
                rejection_reason="Market closed",
            )
        journal = await self._load_journal(managed.journal_id)
        if journal is None:
            raise RuntimeError("Position journal missing; cannot record execution intent")
        quote = self.broker.quotes.get(managed.symbol)
        extended = self._market_status().session.value != "regular"
        order = Order(
            symbol=managed.symbol,
            side=side,
            qty=qty,
            order_type=OrderType.MARKETABLE_LIMIT if extended else OrderType.MARKET,
            limit_price=(quote.ask if side == OrderSide.BUY else quote.bid)
            if extended and quote
            else None,
            extended_hours=extended,
        )
        journal.management_actions.append(
            {"action": "execution_intent", "reason": action, "order": order.model_dump(mode="json")}
        )
        await self.repository.update_journal(journal)
        if self.execution_check:
            await self.execution_check()
        result = await self.broker.submit_order(order)
        if result.status in {
            OrderStatus.PARTIALLY_FILLED,
            OrderStatus.ACCEPTED,
            OrderStatus.SUBMITTED,
        }:
            await self.broker.cancel_order(result.id)
        journal.management_actions[-1]["action"] = "execution_confirmed"
        journal.management_actions[-1]["result_status"] = result.status.value
        journal.management_actions[-1]["fill_result"] = result.model_dump(mode="json")
        journal.management_actions[-1]["consumed"] = result.filled_qty == 0
        # Fill itself is recorded once by the management action/exit ledger.
        journal.management_actions[-1].pop("order", None)
        await self.repository.update_journal(journal)
        return result

    def _profile(self):
        return {
            "conservative": (0.0025, 0.01),
            "balanced": (0.005, 0.02),
            "aggressive": (0.0075, 0.03),
        }[self.settings.nancy_risk_profile]

    def _today(self):
        return (
            self.broker.now_provider().astimezone(ZoneInfo("America/New_York")).date().isoformat()
        )

    def _end_due(self, market):
        return bool(
            market.regular_close
            and self.broker.now_provider()
            >= market.regular_close
            - timedelta(minutes=self.settings.nancy_autonomous_close_buffer_minutes)
        )

    def _entry_rejections(self, opportunity, allow_existing=False):
        reasons = [*self.system_blockers(), *self.status.entry_blockers]
        if self.status.state != PaperSessionState.RUNNING or self.status.halt_latched:
            reasons.append("Session paused, stopped or emergency halted")
        if not self._market_status().orders_allowed or self._end_due(self._market_status()):
            reasons.append("Market closed or session closing")
        if self.entry_schedule:
            schedule_reason = self.entry_schedule()
            if schedule_reason:
                reasons.append(schedule_reason)
        if self.status.trades_today >= min(4, self.settings.nancy_max_trades_per_day):
            reasons.append("Maximum trades/day reached")
        if opportunity.symbol in self.positions and not allow_existing:
            reasons.append("Existing open position already covers symbol")
        if opportunity.direction != SignalDirection.LONG:
            reasons.append("Unsupported direction: autonomous equities are long-only")
        quote = opportunity.quote
        age = (self.broker.now_provider() - quote.timestamp).total_seconds()
        if (
            age < 0
            or age > self.settings.nancy_paper_stale_quote_seconds
            or opportunity.data_freshness.stale
            or any(f.stale for f in opportunity.freshness_by_feed.values())
        ):
            reasons.append("Data stale or future timestamp")
        if (
            opportunity.bar_data_timestamp
            and opportunity.bar_data_timestamp > self.broker.now_provider()
        ):
            reasons.append("Data stale: future bars")
        if self.require_real_data and quote.source != "alpaca":
            reasons.append("Real market data unavailable; demo is research only")
        if (
            not all(isfinite(value) and value > 0 for value in (quote.bid, quote.ask, quote.last))
            or quote.ask < quote.bid
        ):
            reasons.append("Invalid quote")
        if quote.spread_pct > 0.01:
            reasons.append("Spread too wide")
        if quote.volume < 100_000:
            reasons.append("Insufficient liquidity")
        account = self.broker.account
        _, daily_limit = self._profile()
        if account.day_pnl <= -self.broker.day_start_equity * daily_limit:
            reasons.append("Daily loss halt: autonomous profile limit reached")
        if self.risk.drawdown_mode(account).value == "emergency_halt":
            reasons.append("Emergency drawdown halt prevents new orders")
        return reasons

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
                "timestamp": self.now().isoformat(),
            }
        )
        self._consume_execution(journal)
        await self.repository.update_journal(journal)

    def _consume_execution(self, journal):
        for action in reversed(journal.management_actions):
            if action.get("action") == "execution_confirmed" and not action.get("consumed"):
                action["consumed"] = True
                break

    async def _load_journal(self, journal_id: str) -> TradeJournalEntry | None:
        if journal_id in self.journal_cache:
            return self.journal_cache[journal_id]
        entries = await self.repository.list_journal(self.status.session_id, limit=1000)
        for entry in entries:
            if entry.id == journal_id:
                self.journal_cache[journal_id] = entry
                return entry
        return None

    async def _journal_rejection(
        self, opportunity: CompositeOpportunity, reasons: list[str]
    ) -> None:
        journal = self._journal_from_opportunity(
            opportunity, [], reasons, opportunity.quote.ask, None, None, 0, 0
        )
        journal.decision = JournalDecision.REJECTED
        journal.lifecycle = [
            OpportunityLifecycleState.SCANNED.value,
            OpportunityLifecycleState.REJECTED.value,
        ]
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
            timestamp=self.now(),
            session_id=self.status.session_id,
            ticker=opportunity.symbol,
            side=opportunity.direction.value,
            setup_type=opportunity.strategy,
            trend_result={"score": opportunity.trend_score},
            chart_result={"score": opportunity.chart_score},
            opportunity_score=opportunity.score,
            confidence=opportunity.confidence,
            high_conviction=opportunity.high_conviction_candidate,
            entry_proposal={
                "price": entry_price,
                "quote": opportunity.quote.model_dump(mode="json"),
            },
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
                "mode": "paper",
                "trend_regime": opportunity.trend_regime,
                "data_source": opportunity.quote.source,
                "detected_strategies": opportunity.detected_strategies,
                "raw_strategy_signals": [
                    signal.model_dump(mode="json") for signal in opportunity.raw_strategy_signals
                ],
                "confirming_signals": [
                    signal.model_dump(mode="json") for signal in opportunity.confirming_signals
                ],
                "conflicting_signals": [
                    signal.model_dump(mode="json") for signal in opportunity.conflicting_signals
                ],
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
        for symbol, managed in self.positions.items():
            position = self.broker.positions.get(symbol)
            if position:
                position.stop_price = managed.stop_price
                position.target_price = managed.target_price
                position.trailing_stop_price = managed.trailing_stop_price
                position.high_water_mark = managed.high_water_mark
                position.low_water_mark = managed.low_water_mark
                position.current_management_action = managed.last_action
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
            elif (
                "signal conflict" in lowered and DecisionReasonCode.CONFLICTING_SIGNALS not in codes
            ):
                codes.append(DecisionReasonCode.CONFLICTING_SIGNALS)
            elif (
                "maximum trades/day" in lowered and DecisionReasonCode.MAX_DAILY_TRADES not in codes
            ):
                codes.append(DecisionReasonCode.MAX_DAILY_TRADES)
            elif "sector" in lowered and DecisionReasonCode.CORRELATED_EXPOSURE not in codes:
                codes.append(DecisionReasonCode.CORRELATED_EXPOSURE)
            elif "risk meter" in lowered and DecisionReasonCode.RISK_TOO_HIGH not in codes:
                codes.append(DecisionReasonCode.RISK_TOO_HIGH)
            elif (
                "opportunity score" in lowered
                and DecisionReasonCode.OPPORTUNITY_TOO_LOW not in codes
            ):
                codes.append(DecisionReasonCode.OPPORTUNITY_TOO_LOW)
        return codes
