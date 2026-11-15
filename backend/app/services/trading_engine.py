import asyncio
from functools import wraps

from app.adapters.broker.base import BrokerAdapter
from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider, AlpacaFullMarketProvider
from app.adapters.market_data.base import MarketDataProvider
from app.config import Settings
from app.domain.backtesting import Backtester
from app.domain.enums import (
    DecisionReasonCode,
    EngineState,
    MarketDataMode,
    NancyState,
    OpportunityLifecycleState,
    PaperSessionState,
    ReplaySessionState,
    TradingMode,
)
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.planning import MarketRegimeEngine, PremarketIntelligenceEngine
from app.domain.risk import RiskManager
from app.domain.schemas import (
    BacktestResult,
    BasicVsFullMarketComparisonResult,
    BasicVsFullMarketValidationRequest,
    CompositeOpportunity,
    DataCapability,
    DecisionReason,
    EODReport,
    EquityCurvePoint,
    HealthCheck,
    LiveTradingGateStatus,
    LiveValidationReadinessReport,
    Order,
    PaperSessionStatus,
    PerformanceMetrics,
    Position,
    ReplayDayReport,
    ReplayPracticeConfig,
    ReplayPracticeStatus,
    RiskSnapshot,
    ScannerMetrics,
    ScannerSnapshot,
    SystemStatus,
    TradeJournalEntry,
    ValidationRunRequest,
    ValidationRunResult,
    WalkForwardValidationRequest,
    WalkForwardValidationResult,
)
from app.domain.validation import BlindValidationEngine
from app.persistence.journal import AnalyticsEngine, JournalRepository
from app.services.alpha_profit_v4_validation import AlphaProfitV4BlindValidationEngine
from app.services.market_clock import MarketClock
from app.services.notifications import NotificationRouter
from app.services.paper_session import AutonomousPaperTrader
from app.services.replay_session import ReplayPracticeTrader
from app.services.scanner import MarketScanner, build_default_scanner


def _serialized_paper_control(method):
    @wraps(method)
    async def serialized(self, *args, **kwargs):
        async with self._paper_validation_reset_lock:
            return await method(self, *args, **kwargs)

    return serialized


class NancyRuntime:
    USER_HALT_BLOCKER = "User halted new trading"
    USER_REDUCED_RISK_BLOCKER = "User risk reduction active"

    def __init__(self, settings: Settings):
        self.settings = settings
        self._paper_validation_reset_lock = asyncio.Lock()
        self.engine_state = EngineState.STARTING
        self.trading_mode = TradingMode(settings.nancy_trading_mode)
        self.market_data_mode = MarketDataMode(settings.nancy_market_data_mode)
        self.market_data: MarketDataProvider = self._build_market_data(self.market_data_mode)
        self.market_clock = MarketClock(settings)
        self.broker: BrokerAdapter = PaperBroker(
            slippage_bps=settings.nancy_paper_slippage_bps,
            stale_after_seconds=settings.nancy_paper_stale_quote_seconds,
        )
        self.risk = RiskManager(settings)
        self.scanner: MarketScanner = build_default_scanner(self.market_data, settings)
        self.execution = ExecutionIntelligenceEngine()
        self.market_regime = MarketRegimeEngine()
        self.premarket = PremarketIntelligenceEngine()
        self.backtester = Backtester()
        self.notifications = NotificationRouter()
        self.trades_today = 0
        self.system_blockers: list[str] = []
        self.repository = JournalRepository()
        self.analytics = AnalyticsEngine()
        self.paper_session = AutonomousPaperTrader(
            settings=settings,
            broker=self.broker,
            market_data=self.market_data,
            scanner=self.scanner,
            risk=self.risk,
            execution=self.execution,
            repository=self.repository,
            analytics=self.analytics,
        )
        self.replay_session = ReplayPracticeTrader(
            settings=settings,
            risk=self.risk,
            execution=self.execution,
            repository=self.repository,
        )
        self.validation = BlindValidationEngine(settings, self.repository)
        self.engine_state = EngineState.READY

    async def initialize(self) -> None:
        if isinstance(self.broker, PaperBroker):
            await self.paper_session.reconcile_on_startup()
        await self.replay_session.reconcile_on_startup()

    async def shutdown(self) -> None:
        """Persist session state and release background loops without placing orders."""
        try:
            await self.paper_session.shutdown()
        finally:
            await self.replay_session.shutdown()

    def _build_market_data(self, mode: MarketDataMode) -> MarketDataProvider:
        if mode == MarketDataMode.FULL_MARKET:
            return AlpacaFullMarketProvider(self.settings)
        return AlpacaBasicProvider(self.settings)

    async def status(self) -> SystemStatus:
        paper_status = await self.paper_session.get_status()
        replay_status = await self.replay_session.get_status()
        active_mode = (
            TradingMode.REPLAY_PRACTICE
            if replay_status.session_id
            and replay_status.state in {
                ReplaySessionState.RUNNING,
                ReplaySessionState.PAUSED,
                ReplaySessionState.HALTED,
                ReplaySessionState.COMPLETED,
            }
            else self.trading_mode
        )
        return SystemStatus(
            engine_state=self.engine_state,
            nancy_state=await self.nancy_state(),
            trading_mode=active_mode,
            market_data=await self.market_data.capability(),
            turbo_enabled=self.settings.nancy_turbo_enabled,
            high_conviction_enabled=self.settings.nancy_high_conviction_enabled,
            live_trading_enabled=self.settings.nancy_live_trading_enabled,
            paper_trades_used=paper_status.paper_trades_used,
            replay_trades_used=replay_status.replay_trades_used,
            live_trades_used=0,
            checks=await self.health_checks(),
        )

    async def health_checks(self) -> list[HealthCheck]:
        paper_status = await self.paper_session.get_status()
        replay_status = await self.replay_session.get_status()
        checks = [
            HealthCheck(name="api", ok=True, detail="FastAPI process responding"),
            HealthCheck(name="trading_engine", ok=self.engine_state != EngineState.HALTED, detail=self.engine_state),
            HealthCheck(name="broker", ok=True, detail="Paper broker active"),
            HealthCheck(name="market_feed", ok=True, detail=(await self.market_data.capability()).message),
            HealthCheck(name="risk_engine", ok=True, detail="Risk limits configured"),
            HealthCheck(name="paper_session", ok=paper_status.state.value != "halted", detail=paper_status.state.value),
            HealthCheck(name="replay_practice", ok=replay_status.state != ReplaySessionState.HALTED, detail=replay_status.state.value),
            HealthCheck(name="live_gate", ok=not self.settings.nancy_live_trading_enabled, detail="Live mode disabled"),
        ]
        if self.system_blockers:
            checks.append(HealthCheck(name="circuit_breaker", ok=False, detail=", ".join(self.system_blockers)))
        return checks

    async def risk_snapshot(self) -> RiskSnapshot:
        account = await self.broker.get_account()
        positions = await self.broker.get_positions()
        paper_status = await self.paper_session.get_status()
        return self.risk.snapshot(account, positions, paper_status.trades_today, self.system_blockers)

    async def scan(self, limit: int = 30) -> list[CompositeOpportunity]:
        return (await self.scan_snapshot(limit)).opportunities

    async def scan_snapshot(self, limit: int = 30) -> ScannerSnapshot:
        account = await self.broker.get_account()
        positions = await self.broker.get_positions()
        paper_status = await self.paper_session.get_status()
        risk_snapshot = self.risk.snapshot(account, positions, paper_status.trades_today, self.system_blockers)
        snapshot = await self.scanner.scan_snapshot(account, positions, risk_snapshot.score, limit)
        snapshot.market_session = self.market_clock.status()
        enriched = [
            self._apply_approval_context(item, account, positions, paper_status.trades_today, snapshot.market_session.orders_allowed)
            for item in snapshot.opportunities
        ]
        snapshot.opportunities = enriched
        snapshot.metrics = self._scanner_metrics(snapshot)
        snapshot.nancy_state = await self.nancy_state(snapshot)
        self.scanner.latest_snapshot = snapshot
        return snapshot

    async def daily_plan(self) -> dict[str, object]:
        opportunities = await self.scan(limit=20)
        spy = next((item.trend_score for item in opportunities if item.symbol == "SPY"), 55)
        qqq = next((item.trend_score for item in opportunities if item.symbol == "QQQ"), 55)
        regime = self.market_regime.classify(spy, qqq, 45)
        plan = self.premarket.create_daily_plan(opportunities, regime)
        return plan.model_dump(mode="json")

    @_serialized_paper_control
    async def run_paper_cycle(self) -> dict[str, object]:
        if self.engine_state in {EngineState.PAUSED, EngineState.HALTED}:
            return {"action": "skipped", "reason": f"Engine is {self.engine_state}"}
        if (await self.paper_session.get_status()).state.value == "stopped":
            await self.paper_session.start()
        result = await self.paper_session.tick()
        self.trades_today = (await self.paper_session.get_status()).trades_today
        return result

    @_serialized_paper_control
    async def pause(self) -> SystemStatus:
        self.engine_state = EngineState.PAUSED
        await self.paper_session.pause()
        return await self.status()

    @_serialized_paper_control
    async def resume(self) -> SystemStatus:
        self.engine_state = EngineState.READY
        self.system_blockers = [
            blocker
            for blocker in self.system_blockers
            if blocker not in {self.USER_HALT_BLOCKER, self.USER_REDUCED_RISK_BLOCKER}
        ]
        paper_status = await self.paper_session.resume()
        if paper_status.state == PaperSessionState.HALTED:
            self.engine_state = EngineState.HALTED
        return await self.status()

    @_serialized_paper_control
    async def reduce_risk(self) -> dict[str, object]:
        if self.USER_REDUCED_RISK_BLOCKER not in self.system_blockers:
            self.system_blockers.append(self.USER_REDUCED_RISK_BLOCKER)
        await self.broker.cancel_all_orders()
        snapshot = await self.risk_snapshot()
        return {
            "action": "risk_reduced",
            "entry_orders_canceled": True,
            "risk": snapshot.model_dump(mode="json"),
        }

    @_serialized_paper_control
    async def emergency_stop(self, exit_positions: bool = False) -> dict[str, object]:
        self.engine_state = EngineState.HALTED
        if self.USER_HALT_BLOCKER not in self.system_blockers:
            self.system_blockers.append(self.USER_HALT_BLOCKER)
        await self.paper_session.pause()
        await self.paper_session.emergency_halt("User emergency halt")
        before = {order.id for order in await self.broker.get_orders()}
        if exit_positions:
            async with self.paper_session._tick_lock:
                await self.paper_session._exit_all_positions("emergency_stop")
                await self.paper_session._save_status(await self.broker.get_account())
        closed = [order for order in await self.broker.get_orders() if order.id not in before]
        return {
            "state": self.engine_state,
            "entry_orders_canceled": True,
            "positions_closed": [order.model_dump(mode="json") for order in closed],
            "open_positions_remaining": [position.symbol for position in await self.broker.get_positions()],
        }

    async def activate_full_market(self) -> DataCapability:
        provider = AlpacaFullMarketProvider(self.settings)
        capability = await provider.entitlement_test()
        if capability.full_consolidated_equities and capability.real_time_options:
            self.market_data_mode = MarketDataMode.FULL_MARKET
            self.market_data = provider
            self.scanner = build_default_scanner(self.market_data, self.settings)
            self.paper_session.market_data = self.market_data
            self.paper_session.scanner = self.scanner
            capability.full_market_scanner = True
            capability.status_label = "Active"
        return capability

    async def set_basic_market_data(self) -> DataCapability:
        self.market_data_mode = MarketDataMode.BASIC
        self.market_data = AlpacaBasicProvider(self.settings)
        self.scanner = build_default_scanner(self.market_data, self.settings)
        self.paper_session.market_data = self.market_data
        self.paper_session.scanner = self.scanner
        return await self.market_data.capability()

    async def live_gate_status(self) -> LiveTradingGateStatus:
        health = await self.health_checks()
        checks = [
            HealthCheck(name="valid_live_broker_credentials", ok=self.settings.is_live_configured, detail="Separate live credentials configured" if self.settings.is_live_configured else "Missing live credentials"),
            HealthCheck(name="user_authentication", ok=False, detail="Production IdP/passkey integration required before live trading"),
            HealthCheck(name="risk_limits", ok=True, detail="Hard risk limits configured"),
            HealthCheck(name="system_health", ok=all(item.ok for item in health), detail="Health checks completed"),
            HealthCheck(name="broker_reconciliation", ok=False, detail="Live reconciliation not run in development"),
            HealthCheck(name="explicit_confirmation", ok=False, detail="Typed confirmation required"),
        ]
        eligible = all(item.ok for item in checks) and self.settings.nancy_live_trading_enabled
        return LiveTradingGateStatus(
            eligible=eligible,
            checks=checks,
            message="Live trading remains disabled until every gate passes. AI cannot enable it.",
        )

    async def run_backtest(self) -> BacktestResult:
        bars = await self.market_data.get_bars("SPY", limit=90)
        return self.backtester.run_momentum_sample(bars)

    @_serialized_paper_control
    async def start_paper_session(self) -> PaperSessionStatus:
        self.engine_state = EngineState.READY
        return await self.paper_session.start()

    @_serialized_paper_control
    async def stop_paper_session(self, generate_report: bool = True) -> EODReport | PaperSessionStatus:
        return await self.paper_session.stop(generate_report)

    async def paper_session_status(self) -> PaperSessionStatus:
        status = await self.paper_session.get_status()
        status.market_session = self.market_clock.status()
        status.market_status = status.market_session.label
        status.nancy_state = await self.nancy_state()
        return status

    @_serialized_paper_control
    async def paper_session_tick(self) -> dict[str, object]:
        return await self.paper_session.tick()

    async def journal(self, limit: int = 100) -> list[TradeJournalEntry]:
        return await self.paper_session.journal(limit)

    async def performance_metrics(self) -> PerformanceMetrics:
        return await self.paper_session.metrics()

    async def equity_curve(self) -> list[EquityCurvePoint]:
        return await self.repository.equity_curve(self.paper_session.status.session_id)

    async def eod_report(self) -> EODReport:
        return await self.paper_session.generate_eod_report()

    async def start_replay_session(self, config: ReplayPracticeConfig) -> ReplayPracticeStatus:
        self.engine_state = EngineState.READY
        return await self.replay_session.start(config)

    async def replay_session_status(self) -> ReplayPracticeStatus:
        return await self.replay_session.get_status()

    async def replay_session_tick(self) -> dict[str, object]:
        return await self.replay_session.tick()

    async def pause_replay_session(self) -> ReplayPracticeStatus:
        return await self.replay_session.pause()

    async def resume_replay_session(self) -> ReplayPracticeStatus:
        return await self.replay_session.resume()

    async def stop_replay_session(self, generate_report: bool = True) -> ReplayPracticeStatus | ReplayDayReport:
        return await self.replay_session.stop(generate_report)

    async def restart_replay_day(self) -> ReplayPracticeStatus:
        return await self.replay_session.restart_day()

    async def replay_next_day(self) -> ReplayPracticeStatus:
        return await self.replay_session.next_day()

    async def reduce_replay_risk(self) -> dict[str, object]:
        return await self.replay_session.reduce_risk()

    async def halt_replay_session(self) -> ReplayPracticeStatus:
        return await self.replay_session.emergency_halt()

    async def replay_snapshot(self, limit: int = 30) -> ScannerSnapshot:
        return await self.replay_session.scan_snapshot(limit)

    async def replay_journal(self, limit: int = 100) -> list[TradeJournalEntry]:
        return await self.replay_session.journal(limit)

    async def replay_positions(self) -> list[Position]:
        return await self.replay_session.open_positions()

    async def replay_orders(self) -> list[Order]:
        return await self.replay_session.orders()

    async def replay_equity_curve(self) -> list[EquityCurvePoint]:
        return await self.replay_session.equity_curve()

    async def replay_report(self) -> ReplayDayReport | None:
        return await self.replay_session.report()

    async def run_historical_validation(self, request: ValidationRunRequest) -> ValidationRunResult:
        # Each standalone blind run gets a fresh V4 brain so prior research
        # runs cannot contaminate the new out-of-sample replay.
        validation = AlphaProfitV4BlindValidationEngine(
            self.settings,
            self.repository,
        )
        return await validation.run_blind_historical(request)

    async def run_final_holdout_validation(self, request: ValidationRunRequest) -> ValidationRunResult:
        return await self.validation.run_final_holdout(request)

    async def run_walk_forward_validation(
        self, request: WalkForwardValidationRequest
    ) -> WalkForwardValidationResult:
        return await self.validation.run_walk_forward(request)

    async def run_basic_vs_full_validation(
        self, request: BasicVsFullMarketValidationRequest
    ) -> BasicVsFullMarketComparisonResult:
        return await self.validation.run_basic_vs_full_market(request)

    async def validation_runs(self, limit: int = 50) -> list[ValidationRunResult]:
        return await self.repository.list_validation_runs(limit)

    async def latest_validation_run(self) -> ValidationRunResult | None:
        return await self.repository.latest_validation_run()

    async def live_validation_readiness(self) -> LiveValidationReadinessReport:
        return await self.validation.live_readiness()

    async def start_paper_validation(self, starting_balance: float = 2000.0) -> dict[str, object]:
        from app.services.alpha_runtime import ValidationResetBlocked, paper_validation_reset

        try:
            async with paper_validation_reset(self):
                return await self._start_paper_validation(starting_balance)
        except ValidationResetBlocked as exc:
            return exc.payload

    async def _start_paper_validation(self, starting_balance: float) -> dict[str, object]:
        config = self.validation.config_freezer.freeze(
            starting_balance=starting_balance,
            deterministic_seed=42,
            data_provider="real_time_paper",
        )
        await self.repository.save_validation_config(config)
        self.broker = PaperBroker(
            starting_equity=starting_balance,
            slippage_bps=self.settings.nancy_paper_slippage_bps,
            stale_after_seconds=self.settings.nancy_paper_stale_quote_seconds,
        )
        self.paper_session = AutonomousPaperTrader(
            settings=self.settings,
            broker=self.broker,
            market_data=self.market_data,
            scanner=self.scanner,
            risk=self.risk,
            execution=self.execution,
            repository=self.repository,
            analytics=self.analytics,
        )
        status = await self.paper_session.start()
        payload = {
            "status": "TESTING",
            "validation_config_id": config.validation_config_id,
            "paper_session_id": status.session_id,
            "starting_balance": starting_balance,
            "requirements": {
                "trading_days": "30-60",
                "minimum_completed_trades": 100,
                "manual_trade_selection_allowed": False,
                "live_trading_enabled": False,
            },
        }
        saved = await self.repository.save_paper_validation(
            config.validation_config_id,
            status.session_id,
            payload,
        )
        return {"action": "paper_validation_started", "paper_status": status.model_dump(mode="json"), **saved}

    async def nancy_state(self, snapshot: ScannerSnapshot | None = None) -> NancyState:
        replay_status = await self.replay_session.get_status()
        if replay_status.session_id and replay_status.state in {
            ReplaySessionState.RUNNING,
            ReplaySessionState.PAUSED,
            ReplaySessionState.HALTED,
        }:
            return replay_status.nancy_state
        paper_status = await self.paper_session.get_status()
        market_session = self.market_clock.status()
        latest_snapshot = snapshot or self.scanner.latest_snapshot
        if any("reconciliation failed" in event.lower() for event in paper_status.risk_events):
            return NancyState.RECONCILIATION_REQUIRED
        if latest_snapshot.metrics.qualified_symbols and latest_snapshot.metrics.stale >= latest_snapshot.metrics.qualified_symbols:
            return NancyState.DATA_STALE
        if self.engine_state == EngineState.HALTED or paper_status.state == PaperSessionState.HALTED:
            return NancyState.HALTED
        if self.engine_state == EngineState.PAUSED or paper_status.state == PaperSessionState.PAUSED:
            return NancyState.PAUSED
        if self.USER_REDUCED_RISK_BLOCKER in self.system_blockers:
            return NancyState.REDUCED_RISK
        if not market_session.orders_allowed:
            return NancyState.MARKET_CLOSED
        if paper_status.open_positions:
            return NancyState.MANAGING
        if paper_status.last_action == "evaluating":
            return NancyState.EVALUATING
        if paper_status.last_action == "entering":
            return NancyState.ENTERING
        if paper_status.state == PaperSessionState.RUNNING:
            return NancyState.SCANNING
        return NancyState.WATCHING

    def _apply_approval_context(
        self,
        opportunity: CompositeOpportunity,
        account,
        positions: list[Position],
        trades_today: int,
        orders_allowed: bool,
    ) -> CompositeOpportunity:
        if opportunity.data_freshness.stale:
            opportunity.approval_status = "rejected"
            if "Data stale" not in opportunity.rejection_reasons:
                opportunity.rejection_reasons.append("Data stale")
            if DecisionReasonCode.DATA_STALE not in opportunity.rejection_reason_codes:
                opportunity.rejection_reason_codes.append(DecisionReasonCode.DATA_STALE)
            opportunity.decision_reasons.append(
                DecisionReason(
                    code=DecisionReasonCode.DATA_STALE,
                    message="Data freshness exceeded the configured feed-specific threshold.",
                    severity="blocker",
                )
            )
            opportunity.lifecycle = [OpportunityLifecycleState.SCANNED, OpportunityLifecycleState.REJECTED]
            return opportunity
        if not orders_allowed:
            opportunity.approval_status = "watching"
            opportunity.rejection_reasons = ["Market closed; research only until paper orders are allowed"]
            opportunity.rejection_reason_codes = [DecisionReasonCode.MARKET_CLOSED]
            opportunity.decision_reasons = [
                DecisionReason(
                    code=DecisionReasonCode.MARKET_CLOSED,
                    message="Market session does not allow paper orders; opportunity is research/watch-only.",
                    severity="blocker",
                )
            ]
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
            trades_today,
            self.system_blockers,
        )
        existing_codes = list(opportunity.rejection_reason_codes)
        existing_decisions = list(opportunity.decision_reasons)
        opportunity.risk_amount = approval.planned_risk
        opportunity.proposed_position_size = approval.max_position_value
        opportunity.approval_reasons = approval.approval_reasons
        opportunity.rejection_reasons = approval.reasons
        opportunity.approval_status = "approved" if approval.approved else "rejected"
        if approval.approved:
            opportunity.approval_reason_codes = [DecisionReasonCode.APPROVED]
            opportunity.decision_reasons = [
                DecisionReason(
                    code=DecisionReasonCode.APPROVED,
                    message="Composite setup passed risk, execution, and portfolio gates.",
                )
            ]
        else:
            mapped_codes = [self._reason_code_for(message) for message in approval.reasons]
            opportunity.rejection_reason_codes = list(dict.fromkeys([*existing_codes, *mapped_codes]))
            opportunity.decision_reasons = existing_decisions + [
                DecisionReason(
                    code=self._reason_code_for(message),
                    message=message,
                    severity="blocker",
                )
                for message in approval.reasons
            ]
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

    def _reason_code_for(self, message: str) -> DecisionReasonCode:
        text = message.lower()
        if "maximum trades/day" in text:
            return DecisionReasonCode.MAX_DAILY_TRADES
        if "daily" in text or "drawdown" in text:
            return DecisionReasonCode.DRAWDOWN_LIMIT
        if "risk meter" in text:
            return DecisionReasonCode.RISK_TOO_HIGH
        if "opportunity score" in text:
            return DecisionReasonCode.OPPORTUNITY_TOO_LOW
        if "mnpi" in text:
            return DecisionReasonCode.MNPI_BLOCKED
        if "stop" in text:
            return DecisionReasonCode.INVALID_STOP
        if "signal conflict" in text:
            return DecisionReasonCode.CONFLICTING_SIGNALS
        if "buying-power" in text or "buying power" in text:
            return DecisionReasonCode.BUYING_POWER
        if "portfolio exposure" in text:
            return DecisionReasonCode.PORTFOLIO_EXPOSURE
        if "position concentration" in text:
            return DecisionReasonCode.POSITION_CONCENTRATION
        if "sector" in text or "correlation" in text:
            return DecisionReasonCode.CORRELATED_EXPOSURE
        if "high-conviction" in text:
            return DecisionReasonCode.HIGH_CONVICTION_FAILED
        return DecisionReasonCode.RISK_TOO_HIGH


runtime: NancyRuntime | None = None


def get_runtime(settings: Settings) -> NancyRuntime:
    global runtime
    if runtime is None:
        runtime = NancyRuntime(settings)
    return runtime
