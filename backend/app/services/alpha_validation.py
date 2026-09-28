from __future__ import annotations

from collections import Counter
from typing import Any

from app.config import Settings
from app.domain.enums import MarketDataMode, ReplaySessionState, ReplaySpeed
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.risk import RiskManager
from app.domain.schemas import (
    DataQualityReport,
    EquityCurvePoint,
    ReplayPracticeConfig,
    TradeJournalEntry,
    ValidationDailyResult,
    ValidationRunRequest,
    ValidationRunResult,
)
from app.domain.validation import BlindValidationEngine
from app.persistence.journal import JournalRepository
from app.services.alpha_calibration import (
    CalibratedAlphaReplayTrader,
    ShadowLearningAlphaBrain,
)
from app.services.replay_session import ReplayPracticeTrader


class SequentialAlphaReplayTrader(CalibratedAlphaReplayTrader):
    """Replay trader that keeps only knowledge learned from earlier simulated sessions."""

    async def start(self, config: ReplayPracticeConfig):
        # Bypass AlphaReplayTrader.start's single-session reset. The enclosing validation
        # engine creates a fresh Alpha brain for the complete chronological run, so this
        # carries only outcomes that occurred before the current simulated timestamp.
        return await ReplayPracticeTrader.start(self, config)


class AlphaBlindValidationEngine(BlindValidationEngine):
    """Blind historical validation that exercises Nancy's calibrated Alpha trading path."""

    def __init__(self, settings: Settings, repository: JournalRepository) -> None:
        super().__init__(settings, repository)
        self.last_alpha_status: dict[str, object] = {}

    def _build_alpha(self) -> ShadowLearningAlphaBrain:
        return ShadowLearningAlphaBrain(self.settings)

    def _build_trader(self, alpha: ShadowLearningAlphaBrain) -> Any:
        return SequentialAlphaReplayTrader(
            settings=self.settings,
            risk=RiskManager(self.settings),
            execution=ExecutionIntelligenceEngine(),
            repository=self.repository,
            auto_loop=False,
            alpha=alpha,
        )

    def _data_provider_label(self, request: ValidationRunRequest) -> str:
        return (
            "full_market_historical_unavailable"
            if request.data_mode == MarketDataMode.FULL_MARKET
            else "alpha_calibrated_shadow_historical_replay"
        )

    def _validation_note(self) -> str:
        return (
            "Alpha historical replay uses sequential past-only executed-trade and matured "
            "shadow learning with a frozen conservative EV calibration; real-time news/SEC "
            "event latency is not reproduced by bar-only replay."
        )

    @staticmethod
    def _missing_market_data_quality(session_date, exc: RuntimeError) -> DataQualityReport:
        """Record an upstream historical-data hole without inventing replacement prices."""
        note = (
            f"Historical market data unavailable for {session_date.isoformat()}: {exc}. "
            f"No demo or synthetic fallback was used."
        )
        return DataQualityReport(
            real_historical_data=True,
            missing_bars=1,
            data_gaps=1,
            invalid=True,
            notes=[note],
        )

    async def run_blind_historical(
        self,
        request: ValidationRunRequest,
    ) -> ValidationRunResult:
        config = self.config_freezer.freeze(
            starting_balance=request.starting_balance,
            deterministic_seed=request.deterministic_seed,
            data_provider=self._data_provider_label(request),
        )
        await self.repository.save_validation_config(config)
        sessions = self.trading_sessions(request.start_date, request.end_date)
        if request.max_sessions:
            sessions = sessions[: request.max_sessions]
        run_number = await self.repository.next_validation_run_number()
        anti_cherry = self._anti_cherry_picking_passed(request, sessions)
        balance = request.starting_balance
        all_journal: list[TradeJournalEntry] = []
        all_curve: list[EquityCurvePoint] = []
        daily: list[ValidationDailyResult] = []
        quality_reports: list[DataQualityReport] = []
        regime_by_date: dict[str, str] = {}
        simulated_start = simulated_end = None
        calibration_assessments = 0
        calibration_passes = 0
        calibration_rejections: Counter[str] = Counter()
        discovery_rejections: Counter[str] = Counter()
        shadow_registered = 0
        shadow_settled = 0
        shadow_dropped = 0

        # Validation telemetry must capture scanner activity even when
        # Alpha/V4 rejects a candidate before a journal entry is created.
        # These counters are observational only and never affect trading.
        scanner_raw_strategy_detections = 0
        scanner_composite_opportunities_created = 0
        scanner_scan_ticks = 0
        scanner_symbol_timeouts = 0
        scanner_symbol_failures = 0

        # A new brain is created once per chronological run. It is never preloaded with
        # future replay results. Executed and shadow outcomes are learned only after they
        # occur or mature in simulated time.
        alpha = self._build_alpha()

        for session_date in sessions:
            trader = self._build_trader(alpha)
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
            last_scanner_metrics_at = None

            while (
                trader.status.state == ReplaySessionState.RUNNING
                and ticks < max_ticks
            ):
                await trader.tick(advance_minutes=request.tick_minutes)

                # latest_snapshot is refreshed only when a real scanner pass
                # occurs. Do not recount a stale snapshot when scanning is
                # skipped, for example after the daily trade cap is reached.
                scan_metrics = trader.latest_snapshot.metrics
                scan_marker = scan_metrics.generated_at

                if (
                    scan_metrics.symbols_scanned > 0
                    and scan_marker != last_scanner_metrics_at
                ):
                    scanner_raw_strategy_detections += int(
                        scan_metrics.raw_strategy_signals
                    )
                    scanner_composite_opportunities_created += int(
                        getattr(
                            trader.scanner,
                            "last_composites_created",
                            scan_metrics.qualified_symbols,
                        )
                    )
                    scanner_symbol_timeouts += len(
                        getattr(trader.scanner, "last_scan_timeouts", [])
                    )
                    scanner_symbol_failures += len(
                        getattr(trader.scanner, "last_scan_failures", [])
                    )
                    scanner_scan_ticks += 1
                    last_scanner_metrics_at = scan_marker

                ticks += 1
            if trader.status.state == ReplaySessionState.RUNNING:
                trader.status.risk_events.append(
                    "Validation tick guard reached; run halted fail-closed"
                )
                await trader.emergency_halt()

            day_calibration_rejections = 0
            day_discovery_rejections = 0
            calibration_status = getattr(trader.scanner, "calibration_status", None)
            if callable(calibration_status):
                calibration = calibration_status()
                calibration_assessments += int(calibration.get("assessments", 0))
                calibration_passes += int(calibration.get("passes", 0))
                day_rejections_by_reason = calibration.get(
                    "rejections_by_reason",
                    {},
                )
                calibration_rejections.update(day_rejections_by_reason)

                if isinstance(day_rejections_by_reason, dict):
                    day_calibration_rejections = sum(
                        int(value)
                        for value in day_rejections_by_reason.values()
                    )

                day_discovery_reasons = calibration.get(
                    "discovery_rejections",
                    {},
                )

                if isinstance(day_discovery_reasons, dict):
                    discovery_rejections.update(day_discovery_reasons)
                    day_discovery_rejections = sum(
                        int(value)
                        for value in day_discovery_reasons.values()
                    )

                shadow = calibration.get("shadow", {})
                if isinstance(shadow, dict):
                    shadow_registered += int(shadow.get("registered", 0))
                    shadow_settled += int(shadow.get("settled", 0))
                    shadow_dropped += int(shadow.get("dropped", 0))

            final_status = await trader.get_status()
            simulated_end = final_status.simulated_clock or simulated_end
            journal = await trader.journal(limit=10_000)
            curve = await trader.equity_curve()
            provider = trader.market_data
            try:
                regime = (
                    await self.regime_classifier.classify_provider(provider)
                    if provider
                    else "unknown"
                )
                day_quality = (
                    self.data_quality.audit_day(provider, journal)
                    if provider
                    else DataQualityReport(missing_bars=1, invalid=True)
                )
            except RuntimeError as exc:
                # Real historical APIs can have isolated exchange/feed holes. Preserve the
                # period and flag it invalid rather than cherry-picking the date or silently
                # replacing it with demo bars. Non-data runtime errors still fail closed.
                message = str(exc).lower()
                if "historical bars" not in message and "historical data" not in message:
                    raise
                regime = "data unavailable"
                day_quality = self._missing_market_data_quality(session_date, exc)

            regime_by_date[session_date.isoformat()] = regime
            quality_reports.append(day_quality)
            all_journal.extend(journal)
            all_curve.extend(curve)
            daily.append(
                ValidationDailyResult(
                    replay_date=session_date,
                    starting_balance=balance,
                    ending_balance=final_status.current_equity,
                    pnl=round(final_status.current_equity - balance, 2),
                    trades=final_status.completed_trades,
                    # Calibration and Discovery rejects happen before
                    # trade journaling. Trader/journal rejects happen later,
                    # so these stages are disjoint and may be summed.
                    rejected_opportunities=(
                        day_calibration_rejections
                        + day_discovery_rejections
                        + final_status.rejected_opportunities
                    ),
                    market_regime=regime,
                    data_quality=day_quality,
                )
            )
            balance = final_status.current_equity

        combined_quality = self.data_quality.combine(quality_reports)
        combined_quality.notes.append(self._validation_note())
        if request.data_mode == MarketDataMode.FULL_MARKET:
            combined_quality.notes.append(
                "Full Market historical entitlement unavailable in this environment; "
                "comparison uses Basic replay fallback."
            )
            combined_quality.substitutions_modeling.append(
                "full_market_historical_fallback_to_basic"
            )

        metrics = self.analyzer.metrics(
            all_journal,
            all_curve,
            request.starting_balance,
            balance,
            regime_by_date,
        )

        # The journal only contains opportunities that reached the trader.
        # Alpha/V4 may correctly reject strong base-gate candidates before
        # journaling, so merge observational scanner/calibration telemetry
        # into validation reporting without altering any trading decision.
        journal_accounting = metrics.opportunity_accounting
        calibration_rejected = sum(calibration_rejections.values())
        discovery_rejected = sum(discovery_rejections.values())

        # These represent sequential, mutually exclusive rejection stages:
        # calibration -> Discovery/V4 -> trader/execution journal.
        total_rejected = (
            calibration_rejected
            + discovery_rejected
            + journal_accounting.composite_opportunities_rejected
        )

        telemetry_accounting = journal_accounting.model_copy(
            update={
                "raw_strategy_detections": max(
                    journal_accounting.raw_strategy_detections,
                    scanner_raw_strategy_detections,
                ),
                "composite_opportunities_created": max(
                    journal_accounting.composite_opportunities_created,
                    scanner_composite_opportunities_created,
                ),
                "composite_opportunities_evaluated": max(
                    journal_accounting.composite_opportunities_evaluated,
                    calibration_assessments,
                ),
                "composite_opportunities_rejected": total_rejected,
            }
        )

        metrics = metrics.model_copy(
            update={
                "opportunity_accounting": telemetry_accounting,
                "rejected_opportunities": (
                    telemetry_accounting.composite_opportunities_rejected
                ),
            }
        )

        combined_quality.notes.append(
            "Validation scanner telemetry observed "
            f"{scanner_raw_strategy_detections} raw strategy detections and "
            f"{scanner_composite_opportunities_created} composite opportunities "
            f"across {scanner_scan_ticks} scanner ticks. "
            f"Per-symbol analysis recorded {scanner_symbol_timeouts} timeouts and "
            f"{scanner_symbol_failures} isolated failures. "
            "Calibration and Alpha Discovery/V4 candidates rejected before "
            "trade journaling are included in validation opportunity accounting."
        )

        if metrics.reconciliation:
            combined_quality.metrics_reconciled = metrics.reconciliation.reconciled
            combined_quality.reconciliation_error = (
                metrics.reconciliation.reconciliation_error
            )
            combined_quality.invalid = (
                combined_quality.invalid or not metrics.reconciliation.reconciled
            )
        outliers = self.analyzer.outliers(
            all_journal,
            self.thresholds.max_top_trade_dependency_pct,
        )
        result_status, failures = self._status_for(
            request,
            sessions,
            metrics,
            outliers,
            combined_quality,
            anti_cherry,
        )
        self.last_alpha_status = alpha.status()
        self.last_alpha_status["calibration"] = {
            "model_version": getattr(alpha, "MODEL_VERSION", "alpha-calibrated-v2-shadow"),
            "assessments": calibration_assessments,
            "passes": calibration_passes,
            "rejections": sum(calibration_rejections.values()),
            "rejections_by_reason": dict(calibration_rejections),
            "effective_reward_r": self.settings.nancy_alpha_calibrated_effective_reward_r,
            "min_win_probability": self.settings.nancy_alpha_calibrated_min_win_probability,
            "min_expected_value_r": self.settings.nancy_alpha_calibrated_min_expected_value_r,
            "shadow": {
                "registered": shadow_registered,
                "settled": shadow_settled,
                "dropped": shadow_dropped,
                "outcomes_recorded": alpha.shadow_outcomes_recorded,
            },
        }
        result = ValidationRunResult(
            run_id=__import__("uuid").uuid4().hex,
            run_number=run_number,
            mode=request.mode,
            partition=request.partition,
            label=request.label,
            status=result_status,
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
