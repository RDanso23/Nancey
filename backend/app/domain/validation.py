import hashlib
import json
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from itertools import pairwise
from math import sqrt
from uuid import uuid4

import pandas as pd

from app.adapters.market_data.replay import HistoricalReplayProvider
from app.config import Settings
from app.domain.enums import (
    AssetClass,
    JournalDecision,
    MarketDataMode,
    ReplaySessionState,
    ReplaySpeed,
    SignalDirection,
    TradingMode,
    ValidationPartition,
    ValidationRunMode,
    ValidationStatus,
)
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.performance import (
    completed_trade_ledger,
    opportunity_accounting,
    reconcile_completed_trade_ledger,
)
from app.domain.risk import RiskManager
from app.domain.schemas import (
    BasicVsFullMarketComparisonResult,
    BasicVsFullMarketValidationRequest,
    DataQualityReport,
    EquityCurvePoint,
    FrozenValidationConfig,
    HealthCheck,
    LiveValidationReadinessReport,
    OutlierDependencyReport,
    ReplayPracticeConfig,
    TradeJournalEntry,
    ValidationDailyResult,
    ValidationPerformanceMetrics,
    ValidationRunRequest,
    ValidationRunResult,
    ValidationThresholds,
    WalkForwardValidationRequest,
    WalkForwardValidationResult,
    WalkForwardWindowResult,
)
from app.domain.strategies import StrategyRegistry
from app.persistence.journal import JournalRepository
from app.services.market_clock import EASTERN, MarketClock
from app.services.replay_session import ReplayPracticeTrader


class LookAheadGuard:
    def assert_timestamp_available(
        self,
        label: str,
        source_timestamp: datetime | None,
        simulated_clock: datetime,
    ) -> None:
        if source_timestamp is None:
            return
        source = self._aware(source_timestamp)
        clock = self._aware(simulated_clock)
        if source > clock:
            raise ValueError(f"Future-data leakage detected in {label}: {source.isoformat()} > {clock.isoformat()}")

    def assert_bars_available(self, bars: list, simulated_clock: datetime) -> None:
        for bar in bars:
            self.assert_timestamp_available("bar", getattr(bar, "timestamp", None), simulated_clock)

    def assert_quote_available(self, quote, simulated_clock: datetime) -> None:
        self.assert_timestamp_available("quote", getattr(quote, "timestamp", None), simulated_clock)

    def assert_event_payloads_available(
        self,
        label: str,
        events: list[dict],
        simulated_clock: datetime,
    ) -> None:
        for event in events:
            timestamp = event.get("timestamp") or event.get("publication_timestamp")
            if isinstance(timestamp, str):
                timestamp = datetime.fromisoformat(timestamp)
            self.assert_timestamp_available(label, timestamp, simulated_clock)

    def _aware(self, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class ValidationConfigFreezer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def freeze(
        self,
        *,
        starting_balance: float,
        deterministic_seed: int,
        data_provider: str,
    ) -> FrozenValidationConfig:
        strategies = StrategyRegistry()
        payload = {
            "deterministic_seed": deterministic_seed,
            "data_provider": data_provider,
            "starting_balance": starting_balance,
            "strategy_versions": {name: "rules-v1" for name in sorted(strategies.metrics)},
            "scoring_weights": {
                "signal_family_caps": self.settings.signal_family_caps,
                "freshness_thresholds": self.settings.freshness_thresholds_seconds,
            },
            "opportunity_thresholds": {
                "minimum_normal_score": 70,
                "turbo_score": 92,
                "high_conviction_score": 97,
            },
            "risk_rules": {
                "daily_hard_loss_pct": self.settings.nancy_daily_hard_loss_pct,
                "weekly_hard_drawdown_pct": self.settings.nancy_weekly_hard_drawdown_pct,
                "monthly_hard_drawdown_pct": self.settings.nancy_monthly_hard_drawdown_pct,
                "max_portfolio_exposure_pct": self.settings.nancy_max_portfolio_exposure_pct,
                "max_sector_exposure_pct": self.settings.nancy_max_sector_exposure_pct,
            },
            "position_sizing_rules": {
                "max_position_concentration_pct": self.settings.nancy_max_position_concentration_pct,
                "max_high_conviction_exposure_pct": self.settings.nancy_max_high_conviction_exposure_pct,
                "max_simultaneous_positions": self.settings.nancy_max_simultaneous_positions,
            },
            "high_conviction_rules": {
                "enabled": self.settings.nancy_high_conviction_enabled,
                "requires_independent_confirmations": 4,
                "requires_no_material_conflicts": True,
            },
            "trade_frequency_rules": {
                "max_trades_per_day": self.settings.nancy_max_trades_per_day,
                "zero_trade_days_allowed": True,
            },
            "stop_target_logic": {
                "adaptive_atr_stop": True,
                "normal_stop_bounds_pct": [0.008, 0.025],
                "high_conviction_stop_bounds_pct": [0.006, 0.020],
                "target_reward_risk": 2.0,
                "breakeven_at_r": 1.0,
                "trailing_activation_r": 1.5,
                "partial_profit": True,
                "pyramiding_high_conviction_only": True,
            },
            "options_rules": {
                "must_use_actual_historical_contract_data": True,
                "modeling_label_required": True,
            },
            "market_regime_settings": {
                "calendar": "XNYS",
                "timezone": "America/New_York",
                "point_in_time_spy_qqq_confirmation": True,
                "bearish_long_block_score": 42,
                "mixed_market_quality_floor": 88,
                "volatility_position_scaling": True,
            },
            "ai_configuration": {
                "daily_spend_limit_usd": self.settings.nancy_ai_daily_spend_limit_usd,
                "production_auto_tuning_from_single_session": False,
            },
            "raw_settings": self._safe_settings(),
        }
        validation_config_id = hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:24]
        return FrozenValidationConfig(
            validation_config_id=validation_config_id,
            deterministic_seed=deterministic_seed,
            data_provider=data_provider,
            starting_balance=starting_balance,
            trading_mode=TradingMode.REPLAY_PRACTICE,
            **{key: payload[key] for key in payload if key not in {"deterministic_seed", "data_provider", "starting_balance"}},
        )

    def _safe_settings(self) -> dict:
        return {
            key: value
            for key, value in self.settings.model_dump(mode="json").items()
            if "key" not in key.lower() and "secret" not in key.lower()
        }


class MarketRegimeClassifier:
    def classify_bars(self, bars: list) -> str:
        if len(bars) < 2:
            return "unknown"
        first = bars[0].close
        last = bars[-1].close
        if first <= 0:
            return "unknown"
        move = (last - first) / first
        high = max(bar.high for bar in bars)
        low = min(bar.low for bar in bars)
        intraday_range = (high - low) / first
        if intraday_range >= 0.055 and move < -0.01:
            return "risk-off"
        if intraday_range >= 0.055:
            return "high volatility"
        if move >= 0.025:
            return "strong bullish"
        if move >= 0.006:
            return "mild bullish"
        if move <= -0.025:
            return "strong bearish"
        if move <= -0.006:
            return "mild bearish"
        if intraday_range <= 0.015:
            return "low volatility"
        return "sideways/choppy"

    async def classify_provider(self, provider: HistoricalReplayProvider) -> str:
        bounds = provider.session_bounds()
        if not bounds:
            return "market closed"
        _, close_time = bounds
        current = provider.current_time()
        provider.set_time(close_time)
        bars = await provider.get_bars("SPY", limit=500)
        provider.set_time(current)
        return self.classify_bars(bars)


class DataQualityAuditor:
    def audit_day(
        self,
        provider: HistoricalReplayProvider,
        journal: list[TradeJournalEntry],
        leakage_events: int = 0,
        evidence_engine=None,
    ) -> DataQualityReport:
        missing_option_chains = 1 if not provider.options_data_available else 0
        substitutions = list(provider.limitations)
        stale_records = sum(
            1
            for entry in journal
            if "DATA_STALE" in {str(code) for code in entry.rejection_reason_codes}
        )
        invalid = leakage_events > 0
        real_historical = provider.historical_data_source != "basic_demo_historical"
        news_available = bool(
            real_historical
            and evidence_engine
            and getattr(evidence_engine, "news_feed_verified", False)
        )
        sec_available = bool(
            real_historical
            and evidence_engine
            and getattr(evidence_engine, "sec_feed_verified", False)
        )
        macro_available = bool(
            real_historical
            and evidence_engine
            and getattr(evidence_engine, "macro_feed_verified", False)
        )
        option_research_available = bool(
            real_historical
            and evidence_engine
            and getattr(evidence_engine, "option_research_verified", False)
        )
        notes: list[str] = []
        if missing_option_chains:
            if option_research_available:
                notes.append(
                    "Historical option contracts/bars were available for research, but point-in-time historical option BBO execution remains unavailable; option trades are not counted."
                )
            else:
                notes.append(
                    "Historical executable option-chain/BBO data unavailable; option results are not counted as actual contract trades."
                )
        if provider.historical_data_source == "basic_demo_historical":
            notes.append(
                "Basic demo historical bars are suitable for pipeline validation, not official profitability claims."
            )
            notes.append(
                "News, SEC filing, and macro replay feeds are not connected in Basic mode."
            )
        else:
            notes.append(
                "Alpaca historical news feed was queried successfully with strict point-in-time filtering."
                if news_available
                else "Historical news feed was not verified for this session; catalyst/news signals stayed fail-closed."
            )
            if not sec_available:
                notes.append(
                    "Exact point-in-time SEC evidence was unavailable for this session; same-day date-only filing records were not used."
                )
            if not macro_available:
                notes.append(
                    "Point-in-time macro/FRED vintage was unavailable for this session and did not influence decisions."
                )
        return DataQualityReport(
            real_historical_data=real_historical,
            missing_option_chains=missing_option_chains,
            unavailable_news=0 if news_available else 1,
            unavailable_sec_filings=0 if sec_available else 1,
            unavailable_macro=0 if macro_available else 1,
            stale_records=stale_records,
            substitutions_modeling=substitutions,
            future_leakage_events=leakage_events,
            invalid=invalid,
            notes=notes,
        )

    def combine(self, reports: list[DataQualityReport]) -> DataQualityReport:
        combined = DataQualityReport()
        substitutions: list[str] = []
        notes: list[str] = []
        for report in reports:
            combined.missing_bars += report.missing_bars
            combined.missing_quotes += report.missing_quotes
            combined.missing_option_chains += report.missing_option_chains
            combined.stale_records += report.stale_records
            combined.unavailable_news += report.unavailable_news
            combined.unavailable_sec_filings += report.unavailable_sec_filings
            combined.unavailable_macro += report.unavailable_macro
            combined.data_gaps += report.data_gaps
            combined.corrupt_records += report.corrupt_records
            combined.future_leakage_events += report.future_leakage_events
            combined.metrics_reconciled = combined.metrics_reconciled and report.metrics_reconciled
            combined.reconciliation_error = round(
                combined.reconciliation_error + report.reconciliation_error,
                2,
            )
            substitutions.extend(report.substitutions_modeling)
            notes.extend(report.notes)
        combined.substitutions_modeling = sorted(set(substitutions))
        combined.notes = sorted(set(notes))
        combined.real_historical_data = all(report.real_historical_data for report in reports) if reports else False
        combined.invalid = (
            combined.future_leakage_events > 0
            or combined.corrupt_records > 0
            or not combined.metrics_reconciled
        )
        return combined


class ValidationPerformanceAnalyzer:
    def metrics(
        self,
        journal: list[TradeJournalEntry],
        equity_curve: list[EquityCurvePoint],
        starting_balance: float,
        ending_balance: float,
        regime_by_date: dict[str, str] | None = None,
    ) -> ValidationPerformanceMetrics:
        ledger = completed_trade_ledger(journal)
        exited = sorted(
            [entry for entry in journal if entry.decision == JournalDecision.EXITED],
            key=lambda item: item.timestamp,
        )
        rejected = [entry for entry in journal if entry.decision == JournalDecision.REJECTED]
        accounting = opportunity_accounting(journal)
        reconciliation = reconcile_completed_trade_ledger(
            ledger,
            starting_equity=starting_balance,
            ending_equity=ending_balance,
        )
        pnls = [entry.net_pnl for entry in ledger]
        wins = [pnl for pnl in pnls if pnl > 0]
        losses = [pnl for pnl in pnls if pnl < 0]
        breakeven = [pnl for pnl in pnls if pnl == 0]
        max_drawdown, avg_drawdown, recovery = self._drawdown(equity_curve, starting_balance)
        returns = self._returns(equity_curve)
        sharpe = self._sharpe(returns)
        sortino = self._sortino(returns)
        strategy_pnl: dict[str, float] = defaultdict(float)
        regime_pnl: dict[str, float] = defaultdict(float)
        time_pnl: dict[str, float] = defaultdict(float)
        score_pnl: dict[str, float] = defaultdict(float)
        hc_pnl = hc_count = normal_pnl = normal_count = 0
        stock_pnl = stock_count = options_pnl = options_count = 0
        long_pnl = long_count = bearish_pnl = bearish_count = 0
        exposure_values: list[float] = []
        holding_times: list[float] = []
        failed_hc = 0
        ledger_by_id = {item.journal_id: item for item in ledger}

        for entry in exited:
            ledger_entry = ledger_by_id.get(entry.id)
            pnl = ledger_entry.net_pnl if ledger_entry else entry.realized_pnl
            strategy_pnl[entry.setup_type] += pnl
            day_key = entry.timestamp.date().isoformat()
            regime_pnl[(regime_by_date or {}).get(day_key, "unknown")] += pnl
            time_pnl[self._time_bucket(entry.timestamp)] += pnl
            score_pnl[self._score_bucket(entry.opportunity_score)] += pnl
            exposure_values.append(entry.position_value)
            if entry.holding_time_seconds:
                holding_times.append(entry.holding_time_seconds)
            if entry.high_conviction:
                hc_pnl += pnl
                hc_count += 1
            else:
                normal_pnl += pnl
                normal_count += 1
            asset_class = str(entry.actual_fill.get("asset_class") or AssetClass.STOCK)
            if "option" in asset_class:
                options_pnl += pnl
                options_count += 1
            else:
                stock_pnl += pnl
                stock_count += 1
            if entry.side in {SignalDirection.SHORT.value, SignalDirection.LONG_PUT.value, SignalDirection.DEBIT_PUT_SPREAD.value}:
                bearish_pnl += pnl
                bearish_count += 1
            else:
                long_pnl += pnl
                long_count += 1

        for entry in rejected:
            if entry.high_conviction:
                failed_hc += 1

        return ValidationPerformanceMetrics(
            starting_balance=round(starting_balance, 2),
            ending_balance=round(ending_balance, 2),
            net_pnl=reconciliation.ledger_net_pnl,
            return_pct=round((ending_balance - starting_balance) / starting_balance, 4) if starting_balance else 0.0,
            realized_pnl=reconciliation.realized_pnl,
            unrealized_pnl=reconciliation.unrealized_pnl,
            total_trades=len(ledger),
            winning_trades=len(wins),
            losing_trades=len(losses),
            breakeven_trades=len(breakeven),
            win_rate=round(len(wins) / len(ledger), 4) if ledger else None,
            average_winner=round(sum(wins) / len(wins), 2) if wins else None,
            average_loser=round(sum(losses) / len(losses), 2) if losses else None,
            largest_winner=round(max(wins), 2) if wins else None,
            largest_loser=round(min(losses), 2) if losses else None,
            expectancy_per_trade=round(sum(pnls) / len(pnls), 2) if pnls else None,
            profit_factor=round(sum(wins) / abs(sum(losses)), 4) if losses else None,
            sharpe_ratio=sharpe,
            sortino_ratio=sortino,
            maximum_drawdown=round(max_drawdown, 2),
            maximum_drawdown_pct=round(max_drawdown / starting_balance, 4) if starting_balance else 0.0,
            average_drawdown=round(avg_drawdown, 2),
            recovery_time_periods=recovery,
            consecutive_wins=self._streak(pnls, positive=True),
            consecutive_losses=self._streak(pnls, positive=False),
            average_holding_period_seconds=round(sum(holding_times) / len(holding_times), 2) if holding_times else None,
            average_exposure=round(sum(exposure_values) / len(exposure_values), 2) if exposure_values else 0.0,
            estimated_slippage=reconciliation.slippage,
            fees=reconciliation.fees,
            rejected_opportunities=accounting.composite_opportunities_rejected,
            failed_high_conviction_candidates=failed_hc,
            high_conviction_performance={"trades": hc_count, "pnl": round(hc_pnl, 2)},
            normal_turbo_performance={"trades": normal_count, "pnl": round(normal_pnl, 2)},
            stock_performance={"trades": stock_count, "pnl": round(stock_pnl, 2)},
            options_performance={"trades": options_count, "pnl": round(options_pnl, 2)},
            long_performance={"trades": long_count, "pnl": round(long_pnl, 2)},
            short_bearish_performance={"trades": bearish_count, "pnl": round(bearish_pnl, 2)},
            performance_by_strategy={key: round(value, 2) for key, value in strategy_pnl.items()},
            performance_by_market_regime={key: round(value, 2) for key, value in regime_pnl.items()},
            performance_by_time_of_day={key: round(value, 2) for key, value in time_pnl.items()},
            performance_by_opportunity_score_bucket={key: round(value, 2) for key, value in score_pnl.items()},
            completed_trade_ledger=ledger,
            reconciliation=reconciliation,
            opportunity_accounting=accounting,
        )

    def outliers(self, journal: list[TradeJournalEntry], threshold_pct: float) -> OutlierDependencyReport:
        ledger = completed_trade_ledger(journal)
        pnls = [entry.net_pnl for entry in ledger]
        winners = sorted([pnl for pnl in pnls if pnl > 0], reverse=True)
        total = sum(pnls)
        largest = winners[0] if winners else 0.0
        dependency = largest / total if total > 0 and largest > 0 else 0.0
        without_hc = sum(entry.net_pnl for entry in ledger if not entry.high_conviction)
        notes = []
        highly_dependent = dependency >= threshold_pct
        if highly_dependent:
            notes.append("Profitability is highly dependent on the largest winning trade.")
        return OutlierDependencyReport(
            total_profit=round(total, 2),
            largest_trade_profit=round(largest, 2),
            largest_trade_dependency_pct=round(dependency, 4),
            without_top_1_winner=round(total - sum(winners[:1]), 2),
            without_top_3_winners=round(total - sum(winners[:3]), 2),
            without_high_conviction_trades=round(without_hc, 2),
            highly_dependent=highly_dependent,
            notes=notes,
        )

    def _drawdown(self, curve: list[EquityCurvePoint], starting_balance: float) -> tuple[float, float, int | None]:
        if not curve:
            return 0.0, 0.0, None
        peak = starting_balance
        drawdowns: list[float] = []
        max_drawdown = 0.0
        max_recovery: int | None = None
        underwater_start: int | None = None
        for index, point in enumerate(curve):
            if point.equity >= peak:
                peak = point.equity
                if underwater_start is not None:
                    recovery = index - underwater_start
                    max_recovery = max(max_recovery or 0, recovery)
                    underwater_start = None
            drawdown = max(0.0, peak - point.equity)
            if drawdown > 0 and underwater_start is None:
                underwater_start = index
            drawdowns.append(drawdown)
            max_drawdown = max(max_drawdown, drawdown)
        return max_drawdown, sum(drawdowns) / len(drawdowns), max_recovery

    def _returns(self, curve: list[EquityCurvePoint]) -> list[float]:
        returns = []
        for previous, current in pairwise(curve):
            if previous.equity:
                returns.append((current.equity - previous.equity) / previous.equity)
        return returns

    def _sharpe(self, returns: list[float]) -> float | None:
        if len(returns) < 3:
            return None
        mean = sum(returns) / len(returns)
        variance = sum((item - mean) ** 2 for item in returns) / (len(returns) - 1)
        if variance == 0:
            return None
        return round((mean / sqrt(variance)) * sqrt(252), 4)

    def _sortino(self, returns: list[float]) -> float | None:
        downside = [item for item in returns if item < 0]
        if len(returns) < 3 or not downside:
            return None
        mean = sum(returns) / len(returns)
        downside_variance = sum(item**2 for item in downside) / len(downside)
        if downside_variance == 0:
            return None
        return round((mean / sqrt(downside_variance)) * sqrt(252), 4)

    def _streak(self, pnls: list[float], *, positive: bool) -> int:
        best = current = 0
        for pnl in pnls:
            passed = pnl > 0 if positive else pnl < 0
            current = current + 1 if passed else 0
            best = max(best, current)
        return best

    def _score_bucket(self, score: int) -> str:
        bucket = min(100, max(0, score)) // 10 * 10
        return f"{bucket}-{bucket + 9 if bucket < 100 else 100}"

    def _time_bucket(self, value: datetime) -> str:
        ny = value.astimezone(EASTERN)
        if ny.hour < 11:
            return "morning"
        if ny.hour < 14:
            return "midday"
        return "afternoon"


class BlindValidationEngine:
    def __init__(self, settings: Settings, repository: JournalRepository) -> None:
        self.settings = settings
        self.repository = repository
        self.market_clock = MarketClock(settings)
        self.config_freezer = ValidationConfigFreezer(settings)
        self.regime_classifier = MarketRegimeClassifier()
        self.data_quality = DataQualityAuditor()
        self.analyzer = ValidationPerformanceAnalyzer()
        self.lookahead = LookAheadGuard()
        self.thresholds = ValidationThresholds()

    async def run_blind_historical(self, request: ValidationRunRequest) -> ValidationRunResult:
        if self.settings.nancy_replay_historical_source == "alpaca":
            data_provider = (
                f"alpaca_{self.settings.nancy_replay_alpaca_feed}_real_1min_bars_modeled_quotes"
            )
        else:
            data_provider = (
                "full_market_historical_unavailable"
                if request.data_mode == MarketDataMode.FULL_MARKET
                else "basic_demo_historical"
            )
        config = self.config_freezer.freeze(
            starting_balance=request.starting_balance,
            deterministic_seed=request.deterministic_seed,
            data_provider=data_provider,
        )
        await self.repository.save_validation_config(config)
        sessions = self.trading_sessions(request.start_date, request.end_date)
        if request.max_sessions:
            sessions = sessions[: request.max_sessions]
        run_number = await self.repository.next_validation_run_number()
        run_id = str(uuid4())
        anti_cherry = self._anti_cherry_picking_passed(request, sessions)
        balance = request.starting_balance
        all_journal: list[TradeJournalEntry] = []
        all_curve: list[EquityCurvePoint] = []
        daily: list[ValidationDailyResult] = []
        quality_reports: list[DataQualityReport] = []
        regime_by_date: dict[str, str] = {}
        simulated_start = simulated_end = None

        for session_date in sessions:
            trader = ReplayPracticeTrader(
                settings=self.settings,
                risk=RiskManager(self.settings),
                execution=ExecutionIntelligenceEngine(),
                repository=self.repository,
                auto_loop=False,
            )
            status = await trader.start(
                ReplayPracticeConfig(
                    replay_date=session_date,
                    starting_balance=balance,
                    speed=ReplaySpeed.TWENTY_X,
                )
            )
            if simulated_start is None:
                simulated_start = status.simulated_clock
            ticks = 0
            max_ticks = int(450 / request.tick_minutes) + 10
            while trader.status.state == ReplaySessionState.RUNNING and ticks < max_ticks:
                await trader.tick(advance_minutes=request.tick_minutes)
                ticks += 1
            if trader.status.state == ReplaySessionState.RUNNING:
                trader.status.risk_events.append("Validation tick guard reached; run halted fail-closed")
                await trader.emergency_halt()
            final_status = await trader.get_status()
            exact_balance = (
                trader.broker.precise_equity()
                if trader.broker is not None
                else final_status.current_equity
            )
            simulated_end = final_status.simulated_clock or simulated_end
            journal = await trader.journal(limit=10_000)
            curve = await trader.equity_curve()
            provider = trader.market_data
            regime = await self.regime_classifier.classify_provider(provider) if provider else "unknown"
            regime_by_date[session_date.isoformat()] = regime
            evidence_engine = (
                getattr(trader.scanner, "evidence_engine", None)
                if trader.scanner is not None
                else None
            )
            day_quality = (
                self.data_quality.audit_day(
                    provider, journal, evidence_engine=evidence_engine
                )
                if provider
                else DataQualityReport(missing_bars=1, invalid=True)
            )
            quality_reports.append(day_quality)
            all_journal.extend(journal)
            all_curve.extend(curve)
            daily.append(
                ValidationDailyResult(
                    replay_date=session_date,
                    starting_balance=round(balance, 6),
                    ending_balance=round(exact_balance, 6),
                    pnl=round(exact_balance - balance, 2),
                    trades=final_status.completed_trades,
                    rejected_opportunities=final_status.rejected_opportunities,
                    market_regime=regime,
                    data_quality=day_quality,
                )
            )
            balance = exact_balance

        combined_quality = self.data_quality.combine(quality_reports)
        if request.data_mode == MarketDataMode.FULL_MARKET:
            combined_quality.notes.append("Full Market historical entitlement unavailable in this environment; comparison uses Basic replay fallback.")
            combined_quality.substitutions_modeling.append("full_market_historical_fallback_to_basic")
        metrics = self.analyzer.metrics(
            all_journal,
            all_curve,
            request.starting_balance,
            balance,
            regime_by_date,
        )
        if metrics.reconciliation:
            combined_quality.metrics_reconciled = metrics.reconciliation.reconciled
            combined_quality.reconciliation_error = metrics.reconciliation.reconciliation_error
            combined_quality.invalid = combined_quality.invalid or not metrics.reconciliation.reconciled
        outliers = self.analyzer.outliers(all_journal, self.thresholds.max_top_trade_dependency_pct)
        status, failures = self._status_for(request, sessions, metrics, outliers, combined_quality, anti_cherry)
        result = ValidationRunResult(
            run_id=run_id,
            run_number=run_number,
            mode=request.mode,
            partition=request.partition,
            label=request.label,
            status=status,
            validation_config_id=config.validation_config_id,
            official=request.official,
            anti_cherry_picking_passed=anti_cherry,
            start_date=request.start_date,
            end_date=request.end_date,
            simulated_start=simulated_start,
            simulated_end=simulated_end,
            market_regime=self._dominant_regime(regime_by_date),
            current_balance=balance,
            metrics=metrics,
            data_quality=combined_quality,
            outlier_dependency=outliers,
            strategy_contribution=metrics.performance_by_strategy,
            regime_breakdown=metrics.performance_by_market_regime,
            daily_results=daily,
            failure_reasons=failures,
            thresholds=self.thresholds,
        )
        return await self.repository.save_validation_run(result)

    async def run_final_holdout(self, request: ValidationRunRequest) -> ValidationRunResult:
        return await self.run_blind_historical(
            request.model_copy(
                update={
                    "mode": ValidationRunMode.FINAL_HOLDOUT,
                    "partition": ValidationPartition.FINAL_HOLDOUT,
                    "label": "Final Holdout Validation",
                    "official": True,
                }
            )
        )

    async def run_walk_forward(
        self, request: WalkForwardValidationRequest
    ) -> WalkForwardValidationResult:
        config = self.config_freezer.freeze(
            starting_balance=request.starting_balance,
            deterministic_seed=request.deterministic_seed,
            data_provider="walk_forward_basic_demo_historical",
        )
        await self.repository.save_validation_config(config)
        windows: list[WalkForwardWindowResult] = []
        current_start = pd.Timestamp(request.start_date)
        end = pd.Timestamp(request.end_date)
        index = 1
        while current_start < end:
            train_start = current_start.date()
            train_end = (current_start + pd.DateOffset(months=request.training_months) - pd.Timedelta(days=1)).date()
            validation_start_ts = pd.Timestamp(train_end) + pd.Timedelta(days=1)
            validation_end = (
                validation_start_ts + pd.DateOffset(months=request.validation_months) - pd.Timedelta(days=1)
            ).date()
            if pd.Timestamp(validation_end) > end:
                break
            train = await self.run_blind_historical(
                ValidationRunRequest(
                    start_date=train_start,
                    end_date=train_end,
                    starting_balance=request.starting_balance,
                    official=False,
                    partition=ValidationPartition.TRAIN,
                    mode=ValidationRunMode.WALK_FORWARD,
                    deterministic_seed=request.deterministic_seed,
                    tick_minutes=request.tick_minutes,
                    max_sessions=request.max_windows,
                    label=f"Walk-Forward Train Window {index}",
                )
            )
            validation = await self.run_blind_historical(
                ValidationRunRequest(
                    start_date=validation_start_ts.date(),
                    end_date=validation_end,
                    starting_balance=train.metrics.ending_balance,
                    official=True,
                    partition=ValidationPartition.VALIDATION,
                    mode=ValidationRunMode.WALK_FORWARD,
                    deterministic_seed=request.deterministic_seed,
                    tick_minutes=request.tick_minutes,
                    max_sessions=request.max_windows,
                    label=f"Walk-Forward Validation Window {index}",
                )
            )
            windows.append(
                WalkForwardWindowResult(
                    window_id=f"WF-{index:03d}",
                    train_start=train_start,
                    train_end=train_end,
                    validation_start=validation_start_ts.date(),
                    validation_end=validation_end,
                    train_result=train,
                    validation_result=validation,
                )
            )
            if request.max_windows and len(windows) >= request.max_windows:
                break
            current_start += pd.DateOffset(months=request.validation_months)
            index += 1

        aggregate = self._aggregate_validation_metrics(windows, request.starting_balance)
        failures = []
        if not windows:
            failures.append("No complete walk-forward windows fit the requested period")
        if aggregate.total_trades < self.thresholds.min_completed_trades:
            failures.append("Walk-forward validation has insufficient completed trades")
        status = ValidationStatus.PAPER_VALIDATION_REQUIRED if windows and not failures else ValidationStatus.INSUFFICIENT_DATA
        result = WalkForwardValidationResult(
            run_id=str(uuid4()),
            validation_config_id=config.validation_config_id,
            status=status,
            windows=windows,
            aggregate_validation_metrics=aggregate,
            failure_reasons=failures,
        )
        return await self.repository.save_walk_forward_result(result)

    async def run_basic_vs_full_market(
        self, request: BasicVsFullMarketValidationRequest
    ) -> BasicVsFullMarketComparisonResult:
        basic = await self.run_blind_historical(
            ValidationRunRequest(
                start_date=request.start_date,
                end_date=request.end_date,
                starting_balance=request.starting_balance,
                official=False,
                partition=ValidationPartition.OUT_OF_SAMPLE,
                mode=ValidationRunMode.BASIC_VS_FULL_AB,
                data_mode=MarketDataMode.BASIC,
                deterministic_seed=request.deterministic_seed,
                tick_minutes=request.tick_minutes,
                max_sessions=request.max_sessions,
                label="A/B Basic Data",
            )
        )
        full = await self.run_blind_historical(
            ValidationRunRequest(
                start_date=request.start_date,
                end_date=request.end_date,
                starting_balance=request.starting_balance,
                official=False,
                partition=ValidationPartition.OUT_OF_SAMPLE,
                mode=ValidationRunMode.BASIC_VS_FULL_AB,
                data_mode=MarketDataMode.FULL_MARKET,
                deterministic_seed=request.deterministic_seed,
                tick_minutes=request.tick_minutes,
                max_sessions=request.max_sessions,
                label="A/B Full Market Data",
            )
        )
        pnl_delta = full.metrics.net_pnl - basic.metrics.net_pnl
        expectancy_delta = (full.metrics.expectancy_per_trade or 0) - (basic.metrics.expectancy_per_trade or 0)
        full_advantage = pnl_delta - request.estimated_subscription_cost
        conclusion = (
            "FULL MARKET ADVANTAGE"
            if full_advantage > 0 and full.metrics.total_trades >= basic.metrics.total_trades
            else "NO MEASURED FULL MARKET ADVANTAGE"
        )
        result = BasicVsFullMarketComparisonResult(
            run_id=str(uuid4()),
            validation_config_id=basic.validation_config_id,
            basic_result=basic,
            full_market_result=full,
            estimated_subscription_cost=request.estimated_subscription_cost,
            opportunities_detected_delta=full.metrics.rejected_opportunities - basic.metrics.rejected_opportunities,
            trades_executed_delta=full.metrics.total_trades - basic.metrics.total_trades,
            average_execution_quality_delta=0.0,
            options_visibility_delta=0,
            pnl_delta=round(pnl_delta, 2),
            drawdown_delta=round(full.metrics.maximum_drawdown - basic.metrics.maximum_drawdown, 2),
            expectancy_delta=round(expectancy_delta, 2),
            full_market_net_advantage=round(full_advantage, 2),
            conclusion=conclusion,
        )
        return await self.repository.save_market_data_comparison(result)

    async def live_readiness(self) -> LiveValidationReadinessReport:
        latest = await self.repository.latest_validation_run()
        historical_passed = latest is not None and latest.status == ValidationStatus.PAPER_VALIDATION_REQUIRED
        checks = [
            HealthCheck(
                name="historical_validation",
                ok=historical_passed,
                detail=latest.status.value if latest else "No historical validation run found",
            ),
            HealthCheck(
                name="paper_validation",
                ok=False,
                detail="30-60 day real-time paper validation tracker must pass before live validation.",
            ),
            HealthCheck(
                name="live_gate",
                ok=False,
                detail="Live activation still requires explicit user action and existing live-trading security gates.",
            ),
        ]
        return LiveValidationReadinessReport(
            status=ValidationStatus.LIVE_VALIDATION_READY if all(item.ok for item in checks) else ValidationStatus.PAPER_VALIDATION_REQUIRED,
            historical_validation_passed=historical_passed,
            paper_validation_passed=False,
            sufficient_sample=historical_passed,
            live_gate_still_required=True,
            checks=checks,
        )

    def trading_sessions(self, start: date, end: date) -> list[date]:
        if end < start:
            return []
        sessions = self.market_clock.calendar.sessions_in_range(
            pd.Timestamp(start),
            pd.Timestamp(end),
        )
        return [pd.Timestamp(session).date() for session in sessions]

    def _anti_cherry_picking_passed(self, request: ValidationRunRequest, sessions: list[date]) -> bool:
        if not request.official:
            return False
        if not sessions:
            return False
        expected_sessions = self.trading_sessions(request.start_date, request.end_date)
        if request.max_sessions and len(sessions) < len(expected_sessions):
            return False
        return sessions == expected_sessions and len(sessions) >= 20

    def _status_for(
        self,
        request: ValidationRunRequest,
        sessions: list[date],
        metrics: ValidationPerformanceMetrics,
        outliers: OutlierDependencyReport,
        data_quality: DataQualityReport,
        anti_cherry: bool,
    ) -> tuple[ValidationStatus, list[str]]:
        failures = []
        if data_quality.invalid:
            failures.append("Data quality invalidated the run")
            return (
                ValidationStatus.OFFICIAL_VALIDATION_INVALID
                if request.official
                else ValidationStatus.INVALID_DATA_QUALITY
            ), failures
        if not request.official:
            failures.append("Manual/research run is not official validation")
            return ValidationStatus.RESEARCH_REPLAY_NOT_OFFICIAL, failures
        if not data_quality.real_historical_data:
            failures.append("Official validation requires real timestamped historical bars/quotes, not demo data")
        if not data_quality.metrics_reconciled:
            failures.append("Performance metrics failed ledger reconciliation")
        if not anti_cherry:
            failures.append("Official validation requires a continuous predefined period with at least 20 sessions")
        if metrics.total_trades < self.thresholds.min_completed_trades:
            failures.append("Insufficient completed trades for official validation")
        if metrics.expectancy_per_trade is not None and metrics.expectancy_per_trade <= self.thresholds.min_expectancy:
            failures.append("Expectancy is not positive")
        if metrics.profit_factor is not None and metrics.profit_factor < self.thresholds.min_profit_factor:
            failures.append("Profit factor below threshold")
        if metrics.maximum_drawdown_pct > self.thresholds.max_drawdown_pct:
            failures.append("Maximum drawdown exceeds threshold")
        if outliers.highly_dependent:
            failures.append("Outlier dependency too high")
        profitable_regimes = sum(1 for value in metrics.performance_by_market_regime.values() if value > 0)
        if profitable_regimes < self.thresholds.min_profitable_regimes and metrics.total_trades >= self.thresholds.min_completed_trades:
            failures.append("Performance is not positive across enough regimes")
        if failures:
            if (
                not data_quality.real_historical_data
                or not data_quality.metrics_reconciled
                or data_quality.future_leakage_events > 0
            ):
                return ValidationStatus.OFFICIAL_VALIDATION_INVALID, failures
            return (
                ValidationStatus.INSUFFICIENT_DATA
                if metrics.total_trades < self.thresholds.min_completed_trades or not anti_cherry
                else ValidationStatus.FAILED
            ), failures
        return ValidationStatus.PAPER_VALIDATION_REQUIRED, failures

    def _dominant_regime(self, regime_by_date: dict[str, str]) -> str:
        if not regime_by_date:
            return "unknown"
        return Counter(regime_by_date.values()).most_common(1)[0][0]

    def _aggregate_validation_metrics(
        self,
        windows: list[WalkForwardWindowResult],
        starting_balance: float,
    ) -> ValidationPerformanceMetrics:
        if not windows:
            return ValidationPerformanceMetrics(
                starting_balance=starting_balance,
                ending_balance=starting_balance,
                net_pnl=0.0,
                return_pct=0.0,
            )
        ending = windows[-1].validation_result.metrics.ending_balance
        total_trades = sum(window.validation_result.metrics.total_trades for window in windows)
        wins = sum(window.validation_result.metrics.winning_trades for window in windows)
        losses = sum(window.validation_result.metrics.losing_trades for window in windows)
        net = ending - starting_balance
        return ValidationPerformanceMetrics(
            starting_balance=starting_balance,
            ending_balance=ending,
            net_pnl=round(net, 2),
            return_pct=round(net / starting_balance, 4) if starting_balance else 0.0,
            total_trades=total_trades,
            winning_trades=wins,
            losing_trades=losses,
            win_rate=round(wins / total_trades, 4) if total_trades else None,
            expectancy_per_trade=round(
                sum(window.validation_result.metrics.net_pnl for window in windows) / total_trades,
                2,
            )
            if total_trades
            else None,
            maximum_drawdown=max(window.validation_result.metrics.maximum_drawdown for window in windows),
            maximum_drawdown_pct=max(window.validation_result.metrics.maximum_drawdown_pct for window in windows),
        )
