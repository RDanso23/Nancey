from __future__ import annotations

from datetime import datetime

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.replay import HistoricalReplayProvider
from app.domain.chart import ChartIntelligenceEngine
from app.domain.composite import CompositeOpportunityEngine
from app.domain.enums import PaperSessionState, TradingMode
from app.domain.provenance import InformationProvenanceEngine
from app.domain.schemas import (
    CompositeOpportunity,
    ManagedPosition,
    PositionManagementDecision,
    ReplayPracticeConfig,
    utc_now,
)
from app.domain.scoring import OpportunityScorer
from app.domain.strategies import StrategyRegistry
from app.domain.trend import TrendIntelligenceEngine
from app.services.alpha_brain import AlphaIntelligenceBrain
from app.services.alpha_scanner import AlphaMarketScanner
from app.services.paper_session import AutonomousPaperTrader
from app.services.replay_session import ReplayPracticeTrader
from app.services.serialization import serialized


class AlphaPaperTrader(AutonomousPaperTrader):
    def __init__(self, *args, alpha: AlphaIntelligenceBrain, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.alpha = alpha
        self._entry_cooldowns: dict[str, datetime] = {}

    def _cooldown_active(self, symbol: str, now: datetime) -> bool:
        exited_at = self._entry_cooldowns.get(symbol)
        if exited_at is None:
            return False
        minutes = float(getattr(self.settings, "nancy_alpha_reentry_cooldown_minutes", 30.0))
        return (now - exited_at).total_seconds() < minutes * 60

    @serialized
    async def event_tick(self, symbol: str) -> dict[str, object]:
        """Fast path: manage/analyze the ticker that generated the real-time event first."""
        if self.status.state != PaperSessionState.RUNNING:
            return {"action": "skipped", "reason": f"paper session is {self.status.state}"}
        market = self._market_status()
        if not market.orders_allowed:
            return {"action": "skipped", "reason": "market closed", "symbol": symbol}
        self.status.last_tick_at = self.now()
        self.broker.set_market_open(True)
        was_open = symbol in self.positions
        if was_open:
            await self._manage_positions(focus_symbol=symbol)
            # A single event may manage or exit an existing position, but it may not
            # immediately reverse that decision and re-enter on the same event.
            await self._save_status(await self.broker.get_account())
            return {"action": "event_managed", "symbol": symbol, "was_open": True}
        account = await self.broker.get_account()
        positions = await self.broker.get_positions()
        risk = self.risk.snapshot(account, positions, self.status.trades_today)
        if risk.score >= 90 or risk.blockers:
            if "Daily hard-loss threshold reached" in risk.blockers:
                await self.emergency_halt("Daily loss halt")
            return {"action": "event_risk_blocked", "symbol": symbol, "blockers": risk.blockers}
        if self.status.trades_today >= self.settings.nancy_max_trades_per_day:
            return {"action": "event_managed", "symbol": symbol}
        scan_symbol = getattr(self.scanner, "scan_symbol", None)
        if not callable(scan_symbol):
            return {"action": "skipped", "reason": "focus scanner unavailable", "symbol": symbol}
        opportunities = await scan_symbol(account, positions, risk.score, symbol)
        result = (
            await self._consider_entry(opportunities[0])
            if opportunities
            else {"action": "no_setup", "symbol": symbol}
        )
        await self._save_status(await self.broker.get_account())
        return {"action": "event_tick", "symbol": symbol, "result": result}

    @serialized
    async def _consider_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:
        if self._cooldown_active(opportunity.symbol, self.now()):
            reason = "Alpha post-exit cooldown blocks immediate re-entry"
            await self._journal_rejection(opportunity, [reason])
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}
        assessment = self.alpha.assessment_for(opportunity)
        if not assessment.allowed:
            reason = f"Alpha EV gate rejected setup: {assessment.reason}"
            await self._journal_rejection(opportunity, [reason])
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}
        result = await super()._consider_entry(opportunity)
        if result.get("action") == "entered":
            await self._tighten_new_position(opportunity, assessment)
        return result

    async def _tighten_new_position(self, opportunity, assessment) -> None:
        managed = self.positions.get(opportunity.symbol)
        if not managed:
            return
        safe_stop = max(managed.stop_price, assessment.stop_price)
        managed.stop_price = safe_stop
        managed.initial_stop_price = safe_stop
        managed.trailing_stop_price = max(managed.trailing_stop_price, safe_stop)
        managed.target_price = assessment.partial_target_price
        await self.repository.upsert_position(managed, self.status.session_id)
        broker_position = self.broker.positions.get(managed.symbol)
        if broker_position:
            broker_position.stop_price = safe_stop
            broker_position.target_price = managed.target_price
        journal = await self._load_journal(managed.journal_id)
        if journal:
            journal.stop = safe_stop
            journal.targets = [assessment.partial_target_price, assessment.runner_target_price]
            journal.scanner_context["alpha"] = assessment.to_dict()
            journal.scanner_context["profit_objective_policy"] = (
                "stretch only; never chase losses or relax hard risk"
            )
            await self.repository.update_journal(journal)

    async def _manage_positions(
        self,
        focus_symbol: str | None = None,
    ) -> list[PositionManagementDecision]:
        decisions = []
        for symbol, managed in list(self.positions.items()):
            if focus_symbol and symbol != focus_symbol:
                continue
            quote = await self.market_data.get_quote(symbol)
            bars = await self.market_data.get_bars(symbol, limit=30)
            age = (self.now() - quote.timestamp).total_seconds()
            if age < 0 or age > self.settings.nancy_paper_stale_quote_seconds:
                raise RuntimeError("Stale position-management quote")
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
            plan = self.alpha.management_plan(managed, quote, bars, now=self.now())
            managed.stop_price = max(managed.stop_price, plan.stop_price)
            if plan.trailing_active:
                managed.trailing_stop_price = max(managed.trailing_stop_price, plan.stop_price)
            if managed.partial_profit_taken:
                managed.target_price = max(managed.target_price, plan.runner_target_price)
            decision = None
            if plan.exit_reason:
                decision = await self._exit_position(managed, plan.exit_reason)
            elif quote.last <= managed.stop_price:
                decision = await self._exit_position(managed, "alpha_stop")
            elif (
                quote.last <= managed.trailing_stop_price
                and managed.high_water_mark > managed.entry_price
            ):
                decision = await self._exit_position(managed, "alpha_trailing_stop")
            elif plan.take_partial:
                decision = await self._partial_profit(managed)
            elif managed.partial_profit_taken and quote.last >= managed.target_price:
                decision = await self._exit_position(managed, "alpha_runner_target")
            elif self.alpha.should_pyramid(managed, quote, bars):
                decision = await self._pyramid(managed, quote.last)
            else:
                managed.last_action = f"alpha_monitor_{plan.current_r:+.2f}R"
                await self.repository.upsert_position(managed, self.status.session_id)
            if decision:
                decisions.append(decision)
        return decisions

    async def _partial_profit(self, managed: ManagedPosition) -> PositionManagementDecision:
        decision = await super()._partial_profit(managed)
        if managed.qty > 0:
            risk = abs(managed.entry_price - managed.initial_stop_price)
            managed.target_price = round(
                managed.entry_price
                + risk * float(getattr(self.settings, "nancy_alpha_runner_target_r", 3.0)),
                2,
            )
            managed.stop_price = max(
                managed.stop_price,
                round(managed.entry_price + risk * 0.05, 2),
            )
            managed.trailing_stop_price = max(managed.trailing_stop_price, managed.stop_price)
            await self.repository.upsert_position(managed, self.status.session_id)
        return decision

    async def _exit_position(
        self,
        managed: ManagedPosition,
        reason: str,
    ) -> PositionManagementDecision:
        decision = await super()._exit_position(managed, reason)
        if managed.qty <= 0:
            self._entry_cooldowns[managed.symbol] = self.now()
        journal = await self._load_journal(managed.journal_id)
        if journal and journal.decision.value == "exited":
            self.alpha.record_trade(journal)
        return decision


class AlphaReplayTrader(ReplayPracticeTrader):
    def __init__(self, *args, alpha: AlphaIntelligenceBrain, **kwargs) -> None:
        self.alpha = alpha
        self._entry_cooldowns: dict[str, datetime] = {}
        super().__init__(*args, **kwargs)

    async def start(self, config):
        self.alpha.reset_learning()
        self._entry_cooldowns.clear()
        return await super().start(config)

    def _cooldown_active(self, symbol: str, now: datetime) -> bool:
        exited_at = self._entry_cooldowns.get(symbol)
        if exited_at is None:
            return False
        minutes = float(getattr(self.settings, "nancy_alpha_reentry_cooldown_minutes", 30.0))
        return (now - exited_at).total_seconds() < minutes * 60

    def _configure_engines(
        self,
        config: ReplayPracticeConfig,
        starting_clock=None,
    ) -> None:
        self.market_data = HistoricalReplayProvider(
            self.settings,
            config.replay_date,
            starting_clock,
        )
        self.broker = PaperBroker(
            starting_equity=config.starting_balance,
            slippage_bps=self.settings.nancy_paper_slippage_bps,
            stale_after_seconds=90,
            mode=TradingMode.REPLAY_PRACTICE,
            now_provider=self.market_data.current_time,
        )
        self.scanner = AlphaMarketScanner(
            market_data=self.market_data,
            strategies=StrategyRegistry(),
            trend_engine=TrendIntelligenceEngine(),
            chart_engine=ChartIntelligenceEngine(),
            scorer=OpportunityScorer(InformationProvenanceEngine()),
            composite_engine=CompositeOpportunityEngine(
                freshness_thresholds={
                    **self.settings.freshness_thresholds_seconds,
                    # Replay quotes are modeled from completed 1-minute bars.
                    # 90s prevents valid past-only bars from being treated as
                    # stale under the 30s live-quote rule.
                    "quotes": 90.0,
                },
                family_caps=self.settings.signal_family_caps,
                now_provider=self.market_data.current_time,
            ),
            market_clock=self.market_data,
            settings=self.settings,
            max_concurrency=self.settings.nancy_parallel_scan_workers,
            symbol_timeout_seconds=self.settings.nancy_symbol_analysis_timeout_seconds,
            alpha=self.alpha,
        )
        self.positions = {}
        self.journal_cache = {}

    async def _consider_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:
        now = self.status.simulated_clock or utc_now()
        if self._cooldown_active(opportunity.symbol, now):
            reason = "Alpha post-exit cooldown blocks replay re-entry"
            await self._journal_rejection(opportunity, [reason])
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}
        assessment = self.alpha.assessment_for(opportunity)
        if not assessment.allowed:
            reason = f"Alpha EV gate rejected replay setup: {assessment.reason}"
            await self._journal_rejection(opportunity, [reason])
            return {"action": "rejected", "symbol": opportunity.symbol, "reasons": [reason]}
        result = await super()._consider_entry(opportunity)
        if result.get("action") == "entered":
            managed = self.positions.get(opportunity.symbol)
            if managed:
                safe_stop = max(managed.stop_price, assessment.stop_price)
                managed.stop_price = safe_stop
                managed.initial_stop_price = safe_stop
                managed.trailing_stop_price = max(managed.trailing_stop_price, safe_stop)
                managed.target_price = assessment.partial_target_price
                await self.repository.upsert_replay_position(managed, self.status.session_id)
                journal = await self._load_journal(managed.journal_id)
                if journal:
                    journal.stop = safe_stop
                    journal.targets = [
                        assessment.partial_target_price,
                        assessment.runner_target_price,
                    ]
                    journal.scanner_context["alpha"] = assessment.to_dict()
                    await self.repository.update_replay_journal(journal)
        return result

    async def _manage_positions(self) -> list[PositionManagementDecision]:
        assert self.market_data is not None and self.broker is not None
        decisions = []
        for symbol, managed in list(self.positions.items()):
            quote = await self.market_data.get_quote(symbol)
            bars = await self.market_data.get_bars(symbol, limit=30)
            self.broker.set_quote(quote)
            managed.current_price = quote.last
            managed.high_water_mark = max(managed.high_water_mark, quote.last)
            managed.low_water_mark = min(managed.low_water_mark, quote.last)

            # Replay must track the same excursion evidence as paper trading.
            # Discovery/V4 learns exit quality from these realized path metrics.
            managed.max_favorable_excursion = max(
                managed.max_favorable_excursion,
                (managed.high_water_mark - managed.entry_price) * managed.qty,
            )
            managed.max_adverse_excursion = min(
                managed.max_adverse_excursion,
                (managed.low_water_mark - managed.entry_price) * managed.qty,
            )

            plan = self.alpha.management_plan(
                managed,
                quote,
                bars,
                now=self.status.simulated_clock,
            )
            managed.stop_price = max(managed.stop_price, plan.stop_price)
            if plan.trailing_active:
                managed.trailing_stop_price = max(managed.trailing_stop_price, plan.stop_price)
            if managed.partial_profit_taken:
                managed.target_price = max(managed.target_price, plan.runner_target_price)
            decision = None
            if plan.exit_reason:
                decision = await self._exit_position(managed, plan.exit_reason)
            elif quote.last <= managed.stop_price:
                decision = await self._exit_position(managed, "alpha_stop")
            elif (
                quote.last <= managed.trailing_stop_price
                and managed.high_water_mark > managed.entry_price
            ):
                decision = await self._exit_position(managed, "alpha_trailing_stop")
            elif plan.take_partial:
                decision = await self._partial_profit(managed)
            elif managed.partial_profit_taken and quote.last >= managed.target_price:
                decision = await self._exit_position(managed, "alpha_runner_target")
            elif self.market_data.is_complete():
                decision = await self._exit_position(managed, "replay_end_of_day")
            else:
                managed.last_action = f"alpha_monitor_{plan.current_r:+.2f}R"
                await self.repository.upsert_replay_position(managed, self.status.session_id)
            if decision:
                decisions.append(decision)
        return decisions

    async def _exit_position(
        self,
        managed: ManagedPosition,
        reason: str,
    ) -> PositionManagementDecision:
        decision = await super()._exit_position(managed, reason)
        self._entry_cooldowns[managed.symbol] = self.status.simulated_clock or utc_now()
        journal = await self._load_journal(managed.journal_id)
        if journal:
            self.alpha.record_trade(journal)
        return decision
