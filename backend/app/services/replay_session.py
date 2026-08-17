import asyncio
from collections import Counter
from datetime import datetime, timedelta

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.replay import HistoricalReplayProvider
from app.config import Settings
from app.domain.chart import ChartIntelligenceEngine
from app.domain.composite import CompositeOpportunityEngine
from app.domain.enums import (
    DecisionReasonCode,
    JournalDecision,
    NancyState,
    OpportunityLifecycleState,
    OrderSide,
    OrderStatus,
    OrderType,
    ReplaySessionState,
    ReplaySpeed,
    SignalDirection,
    TradingMode,
)
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.performance import (
    completed_trade_ledger,
    opportunity_accounting,
    reconcile_completed_trade_ledger,
)
from app.domain.provenance import InformationProvenanceEngine
from app.domain.regime_filter import adaptive_stop_distance_pct, assess_entry_regime
from app.domain.risk import RiskManager, sector_for_symbol
from app.domain.schemas import (
    AccountSnapshot,
    CompositeOpportunity,
    DecisionReason,
    EquityCurvePoint,
    ManagedPosition,
    MarketSessionStatus,
    Order,
    Position,
    PositionManagementDecision,
    ReplayDayReport,
    ReplayPracticeConfig,
    ReplayPracticeStatus,
    ScannerMetrics,
    ScannerSnapshot,
    TradeJournalEntry,
    utc_now,
)
from app.domain.scoring import OpportunityScorer
from app.domain.strategies import StrategyRegistry
from app.domain.trend import TrendIntelligenceEngine
from app.persistence.journal import JournalRepository
from app.services.scanner import MarketScanner

OPTION_DIRECTIONS = {
    SignalDirection.LONG_CALL,
    SignalDirection.LONG_PUT,
    SignalDirection.DEBIT_CALL_SPREAD,
    SignalDirection.DEBIT_PUT_SPREAD,
}

REPLAY_RISK_REDUCTION_BLOCKER = "Replay user risk reduction active"


class ReplayPracticeTrader:
    def __init__(
        self,
        settings: Settings,
        risk: RiskManager,
        execution: ExecutionIntelligenceEngine,
        repository: JournalRepository,
        auto_loop: bool = True,
    ) -> None:
        self.settings = settings
        self.risk = risk
        self.execution = execution
        self.repository = repository
        self.auto_loop = auto_loop
        self.status = ReplayPracticeStatus(trades_remaining=settings.nancy_max_trades_per_day)
        self.market_data: HistoricalReplayProvider | None = None
        self.broker: PaperBroker | None = None
        self.scanner: MarketScanner | None = None
        self.positions: dict[str, ManagedPosition] = {}
        self.journal_cache: dict[str, TradeJournalEntry] = {}
        self.last_exit_at: dict[str, datetime] = {}
        self.latest_snapshot = ScannerSnapshot()
        self.latest_report: ReplayDayReport | None = None
        self._task: asyncio.Task[None] | None = None

    async def reconcile_on_startup(self) -> None:
        latest = await self.repository.latest_replay_session()
        if not latest or not latest.replay_date:
            return
        self.status = latest
        self._configure_engines(
            ReplayPracticeConfig(
                replay_date=latest.replay_date,
                starting_balance=latest.starting_equity,
                speed=latest.speed,
            ),
            starting_clock=latest.simulated_clock,
        )
        assert self.broker is not None
        if latest.broker_state:
            self.broker.restore_state(latest.broker_state)
        for managed in await self.repository.replay_open_positions(latest.session_id):
            self.positions[managed.symbol] = managed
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
        if latest.state == ReplaySessionState.RUNNING:
            self.status.state = ReplaySessionState.PAUSED
            self.status.last_action = "recovered_paused_after_restart"
            await self._save_status()

    async def start(self, config: ReplayPracticeConfig) -> ReplayPracticeStatus:
        await self.stop(generate_report=False) if self.status.state == ReplaySessionState.RUNNING else None
        self._configure_engines(config)
        assert self.market_data is not None
        self.status = await self.repository.create_replay_session(config)
        self.status.market_session = self.market_data.market_status()
        self.status.market_status = self.status.market_session.label
        self.status.simulated_clock = self.market_data.current_time()
        self.status.limitations = list(self.market_data.limitations)
        self.status.options_data_available = self.market_data.options_data_available
        self.status.historical_data_source = self.market_data.historical_data_source
        if not self.market_data.session_bounds():
            self.status.state = ReplaySessionState.COMPLETED
            self.status.nancy_state = NancyState.MARKET_CLOSED
            self.status.last_action = "historical_market_closed"
            await self._save_status()
            self.latest_report = await self.generate_report()
            return await self.get_status()
        if config.speed == ReplaySpeed.INSTANT:
            await self._run_until_complete()
        else:
            self.status.state = ReplaySessionState.RUNNING
            self.status.nancy_state = NancyState.SCANNING
            self.status.last_action = "started_practice"
            await self._save_status()
            if self.auto_loop and (self._task is None or self._task.done()):
                self._task = asyncio.create_task(self._loop())
        return await self.get_status()

    async def pause(self) -> ReplayPracticeStatus:
        if self.status.state == ReplaySessionState.RUNNING:
            self.status.state = ReplaySessionState.PAUSED
            self.status.nancy_state = NancyState.PAUSED
            self.status.last_action = "paused"
            await self._save_status()
        return await self.get_status()

    async def resume(self) -> ReplayPracticeStatus:
        if self.status.state in {ReplaySessionState.PAUSED, ReplaySessionState.HALTED}:
            if self.status.state == ReplaySessionState.HALTED:
                self.status.risk_events = [
                    event for event in self.status.risk_events if event != "Replay user emergency halt"
                ]
            self.status.state = ReplaySessionState.RUNNING
            self.status.nancy_state = NancyState.SCANNING
            self.status.last_action = "resumed"
            await self._save_status()
            if (
                self.auto_loop
                and self.status.speed != ReplaySpeed.INSTANT
                and (self._task is None or self._task.done())
            ):
                self._task = asyncio.create_task(self._loop())
        return await self.get_status()

    async def stop(self, generate_report: bool = True) -> ReplayPracticeStatus | ReplayDayReport:
        if self.status.state in {ReplaySessionState.RUNNING, ReplaySessionState.PAUSED, ReplaySessionState.HALTED}:
            await self._exit_all_positions("practice_stopped")
            self.status.state = ReplaySessionState.STOPPED
            self.status.stopped_at = utc_now()
            self.status.last_action = "stopped"
            await self._save_status()
            if generate_report:
                self.latest_report = await self.generate_report()
                return self.latest_report
        return await self.get_status()

    async def restart_day(self) -> ReplayPracticeStatus:
        replay_date = self.status.replay_date or utc_now().date()
        balance = self.status.starting_equity
        speed = self.status.speed
        return await self.start(
            ReplayPracticeConfig(replay_date=replay_date, starting_balance=balance, speed=speed)
        )

    async def next_day(self) -> ReplayPracticeStatus:
        if self.market_data:
            next_date = self.market_data.next_trading_day()
        else:
            next_date = self.status.replay_date or utc_now().date()
        return await self.start(
            ReplayPracticeConfig(
                replay_date=next_date,
                starting_balance=self.status.current_equity or self.status.starting_equity,
                speed=self.status.speed,
            )
        )

    async def reduce_risk(self) -> dict[str, object]:
        if REPLAY_RISK_REDUCTION_BLOCKER not in self.status.risk_events:
            self.status.risk_events.append(REPLAY_RISK_REDUCTION_BLOCKER)
        if self.broker:
            await self.broker.cancel_all_orders()
        self.status.last_action = "risk_reduced"
        await self._save_status()
        return {"action": "replay_risk_reduced", "status": (await self.get_status()).model_dump(mode="json")}

    async def emergency_halt(self) -> ReplayPracticeStatus:
        self.status.state = ReplaySessionState.HALTED
        self.status.nancy_state = NancyState.HALTED
        if "Replay user emergency halt" not in self.status.risk_events:
            self.status.risk_events.append("Replay user emergency halt")
        if self.broker:
            await self.broker.cancel_all_orders()
        self.status.last_action = "halted"
        await self._save_status()
        return await self.get_status()

    async def tick(self, advance_minutes: int = 1) -> dict[str, object]:
        if self.status.state != ReplaySessionState.RUNNING:
            return {"action": "skipped", "reason": f"replay session is {self.status.state}"}
        if not self.market_data or not self.broker or not self.scanner:
            return {"action": "skipped", "reason": "replay session is not configured"}

        self.status.last_tick_at = self.market_data.current_time()
        self.status.simulated_clock = self.market_data.current_time()
        self.status.market_session = self.market_data.market_status()
        self.status.market_status = self.status.market_session.label
        self.broker.set_market_open(self.status.market_session.orders_allowed)

        scan_task = (
            asyncio.create_task(self.scan_snapshot(limit=30))
            if self.status.market_session.orders_allowed
            else None
        )
        # Position management and market perception run concurrently. The scanner does not
        # mutate broker state; final entry approval still re-reads account/positions serially.
        await self._manage_positions()
        account = await self.broker.get_account()
        risk_snapshot = self.risk.snapshot(
            account,
            await self.broker.get_positions(),
            self.status.trades_today,
            self.status.risk_events,
        )
        self.status.drawdown_mode = self.risk.drawdown_mode(account)
        if risk_snapshot.score >= 90 or "Daily hard-loss threshold reached" in risk_snapshot.blockers:
            for blocker in risk_snapshot.blockers:
                if blocker not in self.status.risk_events:
                    self.status.risk_events.append(blocker)
            hard_halts = {
                "Daily hard-loss threshold reached",
                "Weekly hard drawdown reached",
                "Monthly hard drawdown reached",
            }
            triggered = next((item for item in risk_snapshot.blockers if item in hard_halts), None)
            if triggered:
                if scan_task is not None and not scan_task.done():
                    scan_task.cancel()
                    await asyncio.gather(scan_task, return_exceptions=True)
                await self.emergency_halt()
                return {"action": "halted", "reason": triggered}

        pre_scanned = await scan_task if scan_task is not None else None
        entries: list[dict[str, object]] = []
        if self.status.state == ReplaySessionState.RUNNING and self.status.market_session.orders_allowed:
            entries = await self._scan_and_enter(
                account,
                opportunities=pre_scanned.opportunities if pre_scanned is not None else None,
            )
        elif self.status.state == ReplaySessionState.RUNNING:
            self.status.nancy_state = NancyState.MARKET_CLOSED
            self.status.last_action = "historical_market_closed_watch"

        account = await self.broker.get_account()
        await self.repository.append_replay_equity(
            self.status.session_id,
            EquityCurvePoint(
                timestamp=self.market_data.current_time(),
                equity=account.equity,
                realized_pnl=account.realized_pnl,
                unrealized_pnl=account.unrealized_pnl,
            ),
        )

        still_open = self.market_data.advance(max(1, advance_minutes))
        self.status.simulated_clock = self.market_data.current_time()
        if not still_open:
            await self._complete_day()
        else:
            await self._save_status()

        return {
            "action": "replay_tick",
            "entries": entries,
            "status": (await self.get_status()).model_dump(mode="json"),
        }

    async def scan_snapshot(self, limit: int = 30) -> ScannerSnapshot:
        if not self.broker or not self.scanner:
            return ScannerSnapshot()
        account = await self.broker.get_account()
        positions = await self.broker.get_positions()
        risk = self.risk.snapshot(account, positions, self.status.trades_today, self.status.risk_events)
        snapshot = await self.scanner.scan_snapshot(account, positions, risk.score, limit)
        snapshot.market_session = self.market_data.market_status() if self.market_data else MarketSessionStatus()
        snapshot.opportunities = [
            self._apply_replay_context(item, account, positions, snapshot.market_session.orders_allowed)
            for item in snapshot.opportunities
        ]
        snapshot.metrics = self._scanner_metrics(snapshot)
        snapshot.nancy_state = self.status.nancy_state
        self.latest_snapshot = snapshot
        return snapshot

    async def get_status(self) -> ReplayPracticeStatus:
        if self.market_data:
            self.status.simulated_clock = self.market_data.current_time()
            self.status.market_session = self.market_data.market_status()
            self.status.market_status = self.status.market_session.label
        if self.broker:
            account = await self.broker.get_account()
            self.status.current_equity = account.equity
            self.status.realized_pnl = account.realized_pnl
            self.status.unrealized_pnl = account.unrealized_pnl
            self.status.daily_pnl = account.day_pnl
            self.status.drawdown_mode = self.risk.drawdown_mode(account)
        self.status.open_positions = len(self.positions)
        journal = await self.repository.list_replay_journal(self.status.session_id, limit=10_000)
        accounting = opportunity_accounting(journal)
        self.status.opportunity_accounting = accounting
        self.status.completed_trades = accounting.executed_trades
        self.status.rejected_opportunities = accounting.composite_opportunities_rejected
        self.status.replay_trades_used = self.status.trades_today
        self.status.paper_trades_used = 0
        self.status.live_trades_used = 0
        self.status.trades_remaining = max(0, self.settings.nancy_max_trades_per_day - self.status.trades_today)
        if self.status.state == ReplaySessionState.HALTED:
            self.status.nancy_state = NancyState.HALTED
        elif self.status.state == ReplaySessionState.PAUSED:
            self.status.nancy_state = NancyState.PAUSED
        elif self.status.state == ReplaySessionState.STOPPED:
            self.status.nancy_state = NancyState.WATCHING
        elif self.status.state == ReplaySessionState.COMPLETED:
            self.status.nancy_state = (
                NancyState.MARKET_CLOSED
                if not self.status.market_session.orders_allowed
                else NancyState.WATCHING
            )
        elif self.status.market_session.orders_allowed:
            self.status.nancy_state = NancyState.MANAGING if self.positions else NancyState.SCANNING
        else:
            self.status.nancy_state = NancyState.MARKET_CLOSED
        return self.status.model_copy(deep=True)

    async def journal(self, limit: int = 100) -> list[TradeJournalEntry]:
        return await self.repository.list_replay_journal(self.status.session_id, limit)

    async def open_positions(self) -> list[Position]:
        return await self.broker.get_positions() if self.broker else []

    async def orders(self) -> list[Order]:
        return await self.broker.get_orders() if self.broker else []

    async def equity_curve(self) -> list[EquityCurvePoint]:
        return await self.repository.replay_equity_curve(self.status.session_id)

    async def report(self) -> ReplayDayReport | None:
        if self.latest_report:
            return self.latest_report
        return await self.repository.latest_replay_report(self.status.session_id)

    async def generate_report(self) -> ReplayDayReport:
        if self.broker:
            account = await self.broker.get_account()
            self.status.current_equity = account.equity
            self.status.realized_pnl = account.realized_pnl
            self.status.unrealized_pnl = account.unrealized_pnl
            self.status.daily_pnl = account.day_pnl
        journal = await self.repository.list_replay_journal(self.status.session_id, limit=10_000)
        curve = await self.repository.replay_equity_curve(self.status.session_id)
        ledger = completed_trade_ledger(journal)
        accounting = opportunity_accounting(journal)
        pnls = [entry.net_pnl for entry in ledger]
        wins = [pnl for pnl in pnls if pnl > 0]
        losses = [pnl for pnl in pnls if pnl < 0]
        strategies = Counter(entry.setup_type for entry in ledger)
        best = max(ledger, key=lambda entry: entry.net_pnl, default=None)
        worst = min(ledger, key=lambda entry: entry.net_pnl, default=None)
        max_drawdown = 0.0
        peak = curve[0].equity if curve else self.status.starting_equity
        for point in curve:
            peak = max(peak, point.equity)
            max_drawdown = max(max_drawdown, peak - point.equity)
        ending = self.status.current_equity
        reconciliation = reconcile_completed_trade_ledger(
            ledger,
            starting_equity=self.status.starting_equity,
            ending_equity=ending,
            unrealized_pnl=self.status.unrealized_pnl,
        )
        pnl = reconciliation.ledger_net_pnl
        report = ReplayDayReport(
            session_id=self.status.session_id or "unknown",
            replay_date=self.status.replay_date or utc_now().date(),
            starting_balance=self.status.starting_equity,
            ending_balance=ending,
            profit_loss=round(pnl, 2),
            realized_pnl=reconciliation.realized_pnl,
            unrealized_pnl=reconciliation.unrealized_pnl,
            fees=reconciliation.fees,
            slippage=reconciliation.slippage,
            return_pct=round(pnl / self.status.starting_equity, 4) if self.status.starting_equity else 0,
            number_of_trades=len(ledger),
            winners=len(wins),
            losers=len(losses),
            win_rate=round(len(wins) / len(ledger), 4) if ledger else None,
            average_winner=round(sum(wins) / len(wins), 2) if wins else None,
            average_loser=round(sum(losses) / len(losses), 2) if losses else None,
            expectancy=round(sum(pnls) / len(pnls), 2) if pnls else None,
            max_drawdown=round(max_drawdown, 2),
            profit_factor=round(sum(wins) / abs(sum(losses)), 2) if losses else None,
            strategies_used=dict(strategies),
            rejected_opportunities=accounting.composite_opportunities_rejected,
            high_conviction_trades=len([entry for entry in ledger if entry.high_conviction]),
            biggest_winner=best.model_dump(mode="json") if best else None,
            biggest_loser=worst.model_dump(mode="json") if worst else None,
            estimated_slippage=reconciliation.slippage,
            completed_trade_ledger=ledger,
            reconciliation=reconciliation,
            opportunity_accounting=accounting,
            limitations=self.status.limitations,
        )
        self.latest_report = await self.repository.save_replay_report(report)
        return self.latest_report

    async def _loop(self) -> None:
        while self.status.state == ReplaySessionState.RUNNING:
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001 - fail closed in autonomous replay loops
                self.status.state = ReplaySessionState.HALTED
                self.status.risk_events.append(f"Replay loop failed closed: {exc.__class__.__name__}")
                self.status.last_action = "halted_replay_loop_failure"
                await self._save_status()
                return
            if self.status.speed == ReplaySpeed.ONE_X:
                await asyncio.sleep(60)
            elif self.status.speed == ReplaySpeed.FIVE_X:
                await asyncio.sleep(12)
            elif self.status.speed == ReplaySpeed.TWENTY_X:
                await asyncio.sleep(3)
            else:
                await asyncio.sleep(0)

    async def _run_until_complete(self) -> None:
        self.status.state = ReplaySessionState.RUNNING
        self.status.nancy_state = NancyState.SCANNING
        max_ticks = 500
        ticks = 0
        while self.status.state == ReplaySessionState.RUNNING and ticks < max_ticks:
            await self.tick()
            ticks += 1
        if ticks >= max_ticks and self.status.state == ReplaySessionState.RUNNING:
            self.status.state = ReplaySessionState.HALTED
            self.status.risk_events.append("Replay failed closed: maximum tick guard reached")
            await self._save_status()

    async def _scan_and_enter(
        self,
        account: AccountSnapshot,
        opportunities: list[CompositeOpportunity] | None = None,
    ) -> list[dict[str, object]]:
        assert self.broker is not None
        del account
        open_symbols = set(self.positions)
        if opportunities is None:
            opportunities = (await self.scan_snapshot(limit=30)).opportunities
        results: list[dict[str, object]] = []
        for opportunity in opportunities:
            if opportunity.symbol in open_symbols:
                await self._journal_rejection(opportunity, ["Existing replay position already covers symbol"])
                continue
            result = await self._consider_entry(opportunity)
            results.append(result)
            if result.get("action") == "entered":
                open_symbols.add(opportunity.symbol)
        return results

    async def _consider_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:
        assert self.broker is not None
        now = self.status.simulated_clock or utc_now()
        last_exit = self.last_exit_at.get(opportunity.symbol)
        if last_exit and now < last_exit + timedelta(minutes=self.settings.nancy_symbol_reentry_cooldown_minutes):
            reason = "Same-symbol re-entry cooldown active"
            await self._journal_rejection(opportunity, [reason])
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}
        bounds = self.market_data.session_bounds() if self.market_data else None
        if bounds and not opportunity.high_conviction_candidate:
            minutes_to_close = (bounds[1] - now).total_seconds() / 60
            if minutes_to_close < self.settings.nancy_min_minutes_to_close_for_new_trade:
                reason = "Too little regular-session time remains for a new non-high-conviction trade"
                await self._journal_rejection(opportunity, [reason])
                return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}
        if opportunity.direction in OPTION_DIRECTIONS and not self.status.options_data_available:
            reason = "Historical options contract data unavailable for Replay Practice"
            await self._journal_rejection(
                opportunity,
                [reason],
                extra_codes=[DecisionReasonCode.HISTORICAL_OPTIONS_UNAVAILABLE],
            )
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}
        if opportunity.data_freshness.stale:
            await self._journal_rejection(opportunity, ["Historical data stale or missing"])
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": ["Historical data stale or missing"]}

        regime = await assess_entry_regime(
            self.market_data,
            direction=opportunity.direction,
            opportunity_score=opportunity.score,
            relative_volume=opportunity.quote.relative_volume,
        )
        if not regime.allowed:
            await self._journal_rejection(opportunity, [regime.reason])
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [regime.reason]}

        execution_quote = await self.market_data.get_execution_quote(opportunity.symbol)
        self.broker.set_quote(execution_quote)
        account = await self.broker.get_account()
        positions = await self.broker.get_positions()
        entry_price = execution_quote.ask
        symbol_bars = await self.market_data.get_bars(opportunity.symbol, limit=30)
        stop_distance_pct = adaptive_stop_distance_pct(
            symbol_bars, entry_price, high_conviction=opportunity.high_conviction_candidate
        )
        stop_price = round(entry_price * (1 - stop_distance_pct), 2)
        target_price = round(entry_price * (1 + stop_distance_pct * 2), 2)
        approval = self.risk.approve_trade(
            account,
            positions,
            opportunity,
            stop_distance_pct,
            self.status.trades_today,
            self.status.risk_events,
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
        journal.scanner_context["replay_mode"] = True
        journal.scanner_context["market_regime_gate"] = regime.as_dict()
        journal.scanner_context["execution_quote"] = execution_quote.model_dump(mode="json")
        if regime.size_multiplier < 1.0:
            journal.approval_reasons.append(
                f"Market regime scaled position to {regime.size_multiplier:.0%}"
            )
        journal.scanner_context["simulated_clock"] = self.status.simulated_clock.isoformat() if self.status.simulated_clock else None
        if not approval.approved:
            journal.decision = JournalDecision.REJECTED
            await self.repository.append_replay_journal(journal)
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": approval.reasons}

        execution = self.execution.plan_entry(execution_quote, opportunity.score)
        if not execution.order_type:
            journal.decision = JournalDecision.REJECTED
            journal.rejection_reasons.append(execution.reason)
            journal.rejection_reason_codes.append(DecisionReasonCode.EXECUTION_REJECTED)
            await self.repository.append_replay_journal(journal)
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [execution.reason]}

        price = execution.limit_price or execution_quote.ask
        qty = int((approval.max_position_value * regime.size_multiplier) / max(price, 1))
        if qty <= 0:
            journal.decision = JournalDecision.REJECTED
            journal.rejection_reasons.append("Position cap is below one whole share")
            journal.rejection_reason_codes.append(DecisionReasonCode.EXECUTION_REJECTED)
            await self.repository.append_replay_journal(journal)
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": journal.rejection_reasons}
        self.status.nancy_state = NancyState.ENTERING
        self.status.last_action = "replay_entering"
        order = Order(
            client_order_id=f"replay:{self.status.session_id}:{opportunity.symbol}:{journal.id}",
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
            fill_entry = filled.filled_avg_price or price
            filled_stop_price = round(fill_entry * (1 - stop_distance_pct), 2)
            filled_target_price = round(fill_entry * (1 + stop_distance_pct * 2), 2)
            journal.stop = filled_stop_price
            journal.targets = [filled_target_price]
            await self.repository.append_replay_journal(journal)
            managed = ManagedPosition(
                journal_id=journal.id,
                symbol=opportunity.symbol,
                qty=filled.filled_qty,
                entry_price=fill_entry,
                current_price=fill_entry,
                stop_price=filled_stop_price,
                initial_stop_price=filled_stop_price,
                target_price=filled_target_price,
                trailing_stop_price=filled_stop_price,
                high_water_mark=fill_entry,
                low_water_mark=fill_entry,
                setup_type=opportunity.strategy,
                high_conviction=opportunity.high_conviction_candidate,
                opened_at=self.status.simulated_clock or utc_now(),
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
            await self.repository.upsert_replay_position(managed, self.status.session_id)
            self.journal_cache[journal.id] = journal
            self.status.trades_today += 1
            self.status.nancy_state = NancyState.MANAGING
            return {"action": "entered", "symbol": opportunity.symbol, "order": filled.model_dump(mode="json")}

        journal.decision = JournalDecision.REJECTED
        journal.rejection_reasons.append(filled.rejection_reason or "Replay order was not filled")
        journal.rejection_reason_codes.append(DecisionReasonCode.EXECUTION_REJECTED)
        await self.repository.append_replay_journal(journal)
        return {"action": "rejected", "symbol": opportunity.symbol, "reasons": journal.rejection_reasons}

    async def _manage_positions(self) -> list[PositionManagementDecision]:
        assert self.market_data is not None and self.broker is not None
        decisions: list[PositionManagementDecision] = []
        for symbol, managed in list(self.positions.items()):
            quote = await self.market_data.get_execution_quote(symbol)
            quote_age = (self.market_data.current_time() - quote.timestamp).total_seconds()
            if quote_age > self.settings.nancy_replay_stale_quote_seconds:
                managed.last_action = "management_blocked_stale_quote"
                if "Stale quote blocked replay position management" not in self.status.risk_events:
                    self.status.risk_events.append("Stale quote blocked replay position management")
                await self.repository.upsert_replay_position(managed, self.status.session_id)
                continue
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
            initial_risk_pct = max(
                abs(managed.entry_price - managed.initial_stop_price) / max(managed.entry_price, 0.01),
                0.005,
            )
            if quote.last >= managed.entry_price * (1 + initial_risk_pct):
                managed.stop_price = max(managed.stop_price, managed.entry_price)
            if quote.last >= managed.entry_price * (1 + initial_risk_pct * 1.5):
                trail_pct = max(0.005, min(0.02, initial_risk_pct * 0.75))
                managed.trailing_stop_price = max(
                    managed.trailing_stop_price,
                    round(managed.high_water_mark * (1 - trail_pct), 2),
                )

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
            elif (
                (self.market_data.current_time() - managed.opened_at)
                >= timedelta(minutes=self.settings.nancy_stalled_trade_minutes)
                and managed.max_favorable_excursion
                < (managed.entry_price - managed.initial_stop_price)
                * managed.qty
                * self.settings.nancy_stalled_trade_min_mfe_r
                and quote.last <= managed.entry_price * (1 + initial_risk_pct * 0.35)
            ):
                decision = await self._exit_position(managed, "stalled_trade")
            elif self.market_data.is_complete():
                decision = await self._exit_position(managed, "replay_end_of_day")
            elif (
                quote.last >= managed.entry_price * (1 + initial_risk_pct * 1.5)
                and managed.high_conviction
                and managed.pyramid_count == 0
                and quote.relative_volume >= 1.5
            ):
                decision = await self._pyramid(managed, quote.last)
            else:
                managed.last_action = "monitor"
                await self.repository.upsert_replay_position(managed, self.status.session_id)
            if decision:
                decisions.append(decision)
        return decisions

    async def _partial_profit(self, managed: ManagedPosition) -> PositionManagementDecision:
        assert self.broker is not None and self.market_data is not None
        execution_quote = await self.market_data.get_execution_quote(managed.symbol)
        self.broker.set_quote(execution_quote)
        managed.current_price = execution_quote.last
        qty = max(1, managed.qty // 2)
        order = await self.broker.submit_order(
            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=qty, order_type=OrderType.MARKET)
        )
        realized = ((order.filled_avg_price or managed.current_price) - managed.entry_price) * order.filled_qty
        managed.qty = max(0, managed.qty - order.filled_qty)
        managed.partial_profit_taken = True
        managed.stop_price = max(managed.stop_price, managed.entry_price)
        initial_risk = max(managed.entry_price - managed.initial_stop_price, managed.entry_price * 0.005)
        managed.target_price = round(
            managed.entry_price + initial_risk * self.settings.nancy_runner_target_r, 2
        )
        managed.last_action = "partial_profit_runner_active"
        await self.repository.upsert_replay_position(managed, self.status.session_id)
        await self._append_management_action(
            managed,
            "partial_profit",
            "Replay target reached; partial profit taken",
            order,
            realized_pnl=realized,
        )
        return PositionManagementDecision(
            symbol=managed.symbol,
            action="partial_profit",
            reason="Replay target reached; partial profit taken",
            qty=order.filled_qty,
            order=order,
            price=order.filled_avg_price,
            timestamp=self.status.simulated_clock or utc_now(),
        )

    async def _pyramid(self, managed: ManagedPosition, reference_price: float) -> PositionManagementDecision:
        assert self.broker is not None and self.market_data is not None
        execution_quote = await self.market_data.get_execution_quote(managed.symbol)
        self.broker.set_quote(execution_quote)
        reference_price = execution_quote.ask
        account = await self.broker.get_account()
        risk_snapshot = self.risk.snapshot(account, await self.broker.get_positions(), self.status.trades_today, self.status.risk_events)
        if risk_snapshot.score >= 50:
            return PositionManagementDecision(symbol=managed.symbol, action="pyramid_rejected", reason="Risk Meter did not allow replay pyramid")
        positions = await self.broker.get_positions()
        equity = max(account.equity, 1.0)
        current_exposure = sum(abs(p.qty * p.market_price) for p in positions)
        current_position_value = abs(managed.qty * reference_price)
        max_concentration = (
            self.settings.nancy_max_high_conviction_exposure_pct
            if managed.high_conviction
            else self.settings.nancy_max_position_concentration_pct
        )
        proposed_sector = sector_for_symbol(managed.symbol)
        same_sector_exposure = sum(
            abs(p.qty * p.market_price)
            for p in positions
            if (p.sector or sector_for_symbol(p.symbol)) == proposed_sector
        )
        add_value = min(
            account.buying_power,
            equity * 0.12,
            max(0.0, equity * max_concentration - current_position_value),
            max(0.0, equity * self.settings.nancy_max_portfolio_exposure_pct - current_exposure),
            max(0.0, equity * self.settings.nancy_max_sector_exposure_pct - same_sector_exposure),
        )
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
        if managed.qty > 0:
            managed.entry_price = (
                managed.entry_price * previous_qty + (order.filled_avg_price or reference_price) * order.filled_qty
            ) / managed.qty
        managed.pyramid_count += 1
        managed.last_action = "pyramided_winner"
        await self.repository.upsert_replay_position(managed, self.status.session_id)
        await self._append_management_action(managed, "pyramided_winner", "Replay winner confirmed; added within risk capacity", order)
        return PositionManagementDecision(symbol=managed.symbol, action="pyramided_winner", reason="Replay winner confirmed", qty=order.filled_qty, order=order, price=order.filled_avg_price)

    async def _exit_position(self, managed: ManagedPosition, reason: str) -> PositionManagementDecision:
        assert self.broker is not None and self.market_data is not None
        self.broker.set_market_open(True)
        execution_quote = await self.market_data.get_execution_quote(managed.symbol)
        self.broker.set_quote(execution_quote)
        managed.current_price = execution_quote.last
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
        self.last_exit_at[managed.symbol] = current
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

    async def _append_management_action(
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
                "timestamp": (self.status.simulated_clock or utc_now()).isoformat(),
            }
        )
        await self.repository.update_replay_journal(journal)

    async def _load_journal(self, journal_id: str) -> TradeJournalEntry | None:
        if journal_id in self.journal_cache:
            return self.journal_cache[journal_id]
        for entry in await self.repository.list_replay_journal(self.status.session_id, limit=1000):
            if entry.id == journal_id:
                self.journal_cache[journal_id] = entry
                return entry
        return None

    async def _journal_rejection(
        self,
        opportunity: CompositeOpportunity,
        reasons: list[str],
        extra_codes: list[DecisionReasonCode] | None = None,
    ) -> None:
        journal = self._journal_from_opportunity(
            opportunity,
            [],
            reasons,
            opportunity.quote.ask,
            None,
            None,
            0,
            0,
        )
        journal.decision = JournalDecision.REJECTED
        journal.rejection_reason_codes.extend(extra_codes or [])
        journal.lifecycle = [OpportunityLifecycleState.SCANNED.value, OpportunityLifecycleState.REJECTED.value]
        journal.scanner_context["replay_mode"] = True
        await self.repository.append_replay_journal(journal)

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
            timestamp=self.status.simulated_clock or utc_now(),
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
            rejection_reason_codes=list(opportunity.rejection_reason_codes),
            lifecycle=[state.value for state in opportunity.lifecycle],
            scanner_context={
                "replay_mode": True,
                "historical_data_source": self.status.historical_data_source,
                "simulated_clock": self.status.simulated_clock.isoformat() if self.status.simulated_clock else None,
                "detected_strategies": opportunity.detected_strategies,
                "raw_strategy_signals": [signal.model_dump(mode="json") for signal in opportunity.raw_strategy_signals],
                "confirming_signals": [signal.model_dump(mode="json") for signal in opportunity.confirming_signals],
                "conflicting_signals": [signal.model_dump(mode="json") for signal in opportunity.conflicting_signals],
                "data_freshness": opportunity.data_freshness.model_dump(mode="json"),
                "freshness_by_feed": {
                    feed: freshness.model_dump(mode="json")
                    for feed, freshness in opportunity.freshness_by_feed.items()
                },
                "score_breakdown": opportunity.opportunity_score_breakdown.model_dump(mode="json"),
                "limitations": self.status.limitations,
            },
        )

    async def _complete_day(self) -> None:
        await self._exit_all_positions("replay_end_of_day")
        if self.broker:
            account = await self.broker.get_account()
            self.status.current_equity = account.equity
            self.status.realized_pnl = account.realized_pnl
            self.status.unrealized_pnl = account.unrealized_pnl
            self.status.daily_pnl = account.day_pnl
        self.status.state = ReplaySessionState.COMPLETED
        self.status.stopped_at = utc_now()
        self.status.last_action = "completed_replay_day"
        await self._save_status()
        self.latest_report = await self.generate_report()

    def _configure_engines(
        self,
        config: ReplayPracticeConfig,
        starting_clock: datetime | None = None,
    ) -> None:
        self.market_data = HistoricalReplayProvider(self.settings, config.replay_date, starting_clock)
        self.broker = PaperBroker(
            starting_equity=config.starting_balance,
            slippage_bps=self.settings.nancy_paper_slippage_bps,
            stale_after_seconds=90,
            mode=TradingMode.REPLAY_PRACTICE,
            now_provider=self.market_data.current_time,
        )
        self.scanner = MarketScanner(
            market_data=self.market_data,
            strategies=StrategyRegistry(),
            trend_engine=TrendIntelligenceEngine(),
            chart_engine=ChartIntelligenceEngine(),
            scorer=OpportunityScorer(InformationProvenanceEngine()),
            composite_engine=CompositeOpportunityEngine(
                freshness_thresholds=self.settings.freshness_thresholds_seconds,
                family_caps=self.settings.signal_family_caps,
                now_provider=self.market_data.current_time,
            ),
            market_clock=self.market_data,
        )
        self.positions = {}
        self.journal_cache = {}
        self.last_exit_at = {}

    def _apply_replay_context(
        self,
        opportunity: CompositeOpportunity,
        account: AccountSnapshot,
        positions: list[Position],
        orders_allowed: bool,
    ) -> CompositeOpportunity:
        if opportunity.direction in OPTION_DIRECTIONS and not self.status.options_data_available:
            opportunity.approval_status = "rejected"
            opportunity.rejection_reasons = ["Historical options contract data unavailable"]
            opportunity.rejection_reason_codes = [DecisionReasonCode.HISTORICAL_OPTIONS_UNAVAILABLE]
            opportunity.decision_reasons = [
                DecisionReason(
                    code=DecisionReasonCode.HISTORICAL_OPTIONS_UNAVAILABLE,
                    message="Replay will not estimate option P/L from underlying stock prices.",
                    severity="blocker",
                )
            ]
            opportunity.lifecycle = [OpportunityLifecycleState.SCANNED, OpportunityLifecycleState.REJECTED]
            return opportunity
        if opportunity.data_freshness.stale:
            opportunity.approval_status = "rejected"
            opportunity.rejection_reasons = ["Historical data stale or missing"]
            opportunity.rejection_reason_codes = [DecisionReasonCode.HISTORICAL_DATA_MISSING]
            opportunity.lifecycle = [OpportunityLifecycleState.SCANNED, OpportunityLifecycleState.REJECTED]
            return opportunity
        if not orders_allowed:
            opportunity.approval_status = "watching"
            opportunity.rejection_reasons = ["Historical market closed at this simulated time"]
            opportunity.rejection_reason_codes = [DecisionReasonCode.MARKET_CLOSED]
            if OpportunityLifecycleState.WATCHING not in opportunity.lifecycle:
                opportunity.lifecycle.append(OpportunityLifecycleState.WATCHING)
            return opportunity
        entry = opportunity.proposed_entry or opportunity.quote.ask
        stop = opportunity.stop or entry * 0.96
        stop_distance_pct = abs(entry - stop) / entry if entry else 0.0
        approval = self.risk.approve_trade(
            account,
            positions,
            opportunity,
            stop_distance_pct,
            self.status.trades_today,
            self.status.risk_events,
        )
        opportunity.risk_amount = approval.planned_risk
        opportunity.proposed_position_size = approval.max_position_value
        opportunity.approval_reasons = approval.approval_reasons
        opportunity.rejection_reasons = approval.reasons
        opportunity.approval_status = "approved" if approval.approved else "rejected"
        opportunity.approval_reason_codes = [DecisionReasonCode.APPROVED] if approval.approved else []
        opportunity.lifecycle = [
            OpportunityLifecycleState.SCANNED,
            OpportunityLifecycleState.QUALIFIED,
            OpportunityLifecycleState.APPROVED if approval.approved else OpportunityLifecycleState.REJECTED,
        ]
        return opportunity

    def _scanner_metrics(self, snapshot: ScannerSnapshot) -> ScannerMetrics:
        return snapshot.metrics.model_copy(
            update={
                "qualified_symbols": len(snapshot.opportunities),
                "approved": sum(1 for item in snapshot.opportunities if item.approval_status == "approved"),
                "watching": sum(1 for item in snapshot.opportunities if item.approval_status == "watching"),
                "rejected": sum(1 for item in snapshot.opportunities if item.approval_status == "rejected"),
                "stale": sum(1 for item in snapshot.opportunities if item.data_freshness.stale),
            }
        )

    async def _save_status(self) -> None:
        if self.broker:
            account = await self.broker.get_account()
            self.status.current_equity = account.equity
            self.status.realized_pnl = account.realized_pnl
            self.status.unrealized_pnl = account.unrealized_pnl
            self.status.daily_pnl = account.day_pnl
            self.status.broker_state = self.broker.snapshot_state()
        self.status.open_positions = len(self.positions)
        await self.repository.update_replay_session(self.status)
