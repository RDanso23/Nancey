from __future__ import annotations

from collections import Counter

from app.adapters.market_data.base import MarketDataProvider
from app.config import Settings
from app.domain.schemas import CompositeOpportunity
from app.services.alpha_brain import AlphaIntelligenceBrain, SetupStats
from app.services.alpha_scanner import AlphaMarketScanner, build_alpha_scanner
from app.services.alpha_traders import AlphaReplayTrader


class CalibratedAlphaMarketScanner(AlphaMarketScanner):
    """Conservative Alpha gate calibrated to observed out-of-period failure modes.

    The original Alpha layer remains responsible for market structure, public-catalyst,
    true-relative-strength and baseline EV checks. This layer is deliberately stricter:
    it uses a lower cold-start prior, the actual partial/runner payoff assumption, and
    faster past-only circuit breakers. It never expands Nancy's hard risk envelope.
    """

    MODEL_VERSION = "alpha-calibrated-v2"

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calibration_assessments = 0
        self.calibration_passes = 0
        self.calibration_rejections: Counter[str] = Counter()

    @staticmethod
    def _clamp(value: float, low: float, high: float) -> float:
        return max(low, min(high, value))

    def _early_negative_setup(self, stats: SetupStats | None) -> bool:
        if not stats:
            return False
        return bool(
            stats.sample_size >= self.settings.nancy_alpha_negative_setup_min_samples
            and stats.expectancy_r <= self.settings.nancy_alpha_negative_setup_expectancy_r
            and stats.profit_factor < self.settings.nancy_alpha_negative_setup_max_profit_factor
        )

    def _early_negative_strategy(self, stats: SetupStats | None) -> bool:
        if not stats:
            return False
        severe = (
            stats.sample_size >= self.settings.nancy_alpha_negative_strategy_min_samples
            and stats.expectancy_r <= self.settings.nancy_alpha_negative_strategy_expectancy_r
            and stats.profit_factor < self.settings.nancy_alpha_negative_strategy_max_profit_factor
        )
        persistent = (
            stats.sample_size >= self.settings.nancy_alpha_persistent_strategy_min_samples
            and stats.expectancy_r < 0
            and stats.profit_factor < self.settings.nancy_alpha_persistent_strategy_max_profit_factor
        )
        return bool(severe or persistent)

    def _reject(self, opportunity: CompositeOpportunity, reason: str) -> bool:
        assessment = self.alpha.last_assessments.get(opportunity.symbol)
        if assessment is not None:
            assessment.allowed = False
            assessment.reason = reason
            self.alpha.last_assessments[opportunity.symbol] = assessment
        self.calibration_rejections[reason] += 1
        # The first-generation Alpha counter only counted its own optimistic gate.
        # Count calibrated blocks too so observability reflects real entry suppression.
        self.alpha.entries_blocked_by_alpha += 1
        return False

    def _profit_quality_pass(self, opportunity: CompositeOpportunity) -> bool:
        if not super()._profit_quality_pass(opportunity):
            return False
        if not self.settings.nancy_alpha_calibration_enabled:
            return True

        self.calibration_assessments += 1
        assessment = self.alpha.last_assessments.get(opportunity.symbol)
        if assessment is None:
            assessment = self.alpha.apply_assessment(opportunity)
        feature = self.alpha.features.get(opportunity.symbol, {})
        catalyst = self.alpha.catalyst_context(
            opportunity.symbol,
            opportunity.direction,
            opportunity.quote.timestamp,
        )
        setup = self.alpha.setup_stats.get(assessment.fingerprint)
        strategy = self.alpha.strategy_stats.get(opportunity.strategy)
        consensus = self._signal_consensus(opportunity)
        relative_5 = float(feature.get("relative_strength_5m") or 0.0)
        relative_15 = float(feature.get("relative_strength_15m") or 0.0)
        volume_accel = float(feature.get("volume_accel") or 1.0)
        atr_pct = float(feature.get("atr_pct") or 0.0)
        aligned_catalyst = int(catalyst["aligned_score"])
        adverse_catalyst = int(catalyst["adverse_score"])
        has_verified_catalyst = (
            aligned_catalyst >= self.settings.nancy_alpha_min_directional_catalyst_score
        )
        time_bucket = assessment.fingerprint.rsplit("|", 1)[-1]

        # A deliberately conservative cold-start probability. Score 82 by itself is not
        # treated as a ~60% win-rate setup; it must earn probability through excess score,
        # execution, independent confirmation, SPY/QQQ outperformance and tape quality.
        p = self.settings.nancy_alpha_calibrated_base_win_probability
        p += max(0.0, opportunity.score - self.settings.nancy_turbo_min_entry_score) * 0.006
        p += max(
            0.0,
            opportunity.execution_score - self.settings.nancy_profit_quality_min_execution_score,
        ) * 0.0012
        p += max(
            0,
            opportunity.independent_confirmation_count
            - self.settings.nancy_profit_quality_min_confirmations,
        ) * 0.012
        p += max(0.0, consensus - self.settings.nancy_profit_quality_min_signal_consensus) * 0.08
        p += self._clamp(relative_15, -0.005, 0.015) * 5.0
        p += self._clamp(relative_5, -0.005, 0.010) * 2.5
        p += self._clamp(volume_accel - 1.0, 0.0, 1.0) * 0.025
        p += aligned_catalyst / 2500.0
        p -= adverse_catalyst / 1200.0

        if time_bucket == "late" and not has_verified_catalyst:
            p -= self.settings.nancy_alpha_late_day_probability_penalty
        if atr_pct <= self.settings.nancy_alpha_low_volatility_atr_pct and not has_verified_catalyst:
            p -= self.settings.nancy_alpha_low_volatility_probability_penalty
        headwind = self.settings.nancy_alpha_benchmark_headwind_15m
        broad_selloff = (
            float(feature.get("spy_return_15m") or 0.0) <= headwind
            and float(feature.get("qqq_return_15m") or 0.0) <= headwind
        )
        if broad_selloff and not has_verified_catalyst:
            p -= self.settings.nancy_alpha_broad_selloff_probability_penalty

        # Learn much earlier than the old 8-12 trade circuit breaker, while still avoiding
        # one-trade overreaction. Bayesian shrinkage keeps small samples from dominating.
        prior_strength = self.settings.nancy_alpha_calibrated_learning_prior_strength
        if strategy and strategy.sample_size >= 3:
            posterior = (strategy.wins + p * prior_strength) / (
                strategy.sample_size + prior_strength
            )
            p = p * 0.55 + posterior * 0.45
            p += self._clamp(strategy.expectancy_r, -0.5, 0.5) * 0.06
        if setup and setup.sample_size >= 3:
            posterior = (setup.wins + p * prior_strength) / (
                setup.sample_size + prior_strength
            )
            p = p * 0.50 + posterior * 0.50
            p += self._clamp(setup.expectancy_r, -0.5, 0.5) * 0.08

        p = self._clamp(p, 0.10, 0.72)
        effective_reward_r = self.settings.nancy_alpha_calibrated_effective_reward_r
        expected_r = (
            p * effective_reward_r
            - (1.0 - p)
            - float(assessment.transaction_cost_r)
        )
        assessment.win_probability = round(p, 4)
        assessment.expected_value_r = round(expected_r, 4)

        cold_start = (setup is None or setup.sample_size < 3) and (
            strategy is None or strategy.sample_size < 4
        )
        if cold_start and not has_verified_catalyst:
            if opportunity.score < self.settings.nancy_alpha_cold_start_min_score:
                return self._reject(opportunity, "calibrated cold-start score below evidence threshold")
            if relative_15 < self.settings.nancy_alpha_cold_start_min_relative_strength_15m:
                return self._reject(opportunity, "calibrated cold-start 15m relative strength too weak")
            if relative_5 < self.settings.nancy_alpha_cold_start_min_relative_strength_5m:
                return self._reject(opportunity, "calibrated cold-start 5m relative strength too weak")

        negative_setup = self._early_negative_setup(setup)
        negative_strategy = self._early_negative_strategy(strategy)
        evidence_override = bool(
            has_verified_catalyst
            and opportunity.score >= self.settings.nancy_alpha_negative_learning_override_score
            and expected_r >= self.settings.nancy_alpha_negative_learning_override_expected_r
        )
        if negative_setup and not evidence_override:
            return self._reject(opportunity, "past-only fast circuit breaker: negative setup fingerprint")
        if negative_strategy and not evidence_override:
            return self._reject(opportunity, "past-only fast circuit breaker: negative strategy")
        if p < self.settings.nancy_alpha_calibrated_min_win_probability:
            return self._reject(opportunity, "calibrated win probability below threshold")
        if expected_r < self.settings.nancy_alpha_calibrated_min_expected_value_r:
            return self._reject(opportunity, "calibrated net expected value below threshold")

        assessment.allowed = True
        assessment.reason = "calibrated positive expected value with sufficient evidence"
        self.alpha.last_assessments[opportunity.symbol] = assessment
        self.calibration_passes += 1
        return True

    def calibration_status(self) -> dict[str, object]:
        return {
            "model_version": self.MODEL_VERSION,
            "enabled": self.settings.nancy_alpha_calibration_enabled,
            "assessments": self.calibration_assessments,
            "passes": self.calibration_passes,
            "rejections": sum(self.calibration_rejections.values()),
            "rejections_by_reason": dict(self.calibration_rejections),
            "effective_reward_r": self.settings.nancy_alpha_calibrated_effective_reward_r,
            "min_win_probability": self.settings.nancy_alpha_calibrated_min_win_probability,
            "min_expected_value_r": self.settings.nancy_alpha_calibrated_min_expected_value_r,
        }


class CalibratedAlphaReplayTrader(AlphaReplayTrader):
    """Replay trader using the exact calibrated scanner used by paper trading."""

    def _configure_engines(self, config, starting_clock=None) -> None:
        super()._configure_engines(config, starting_clock)
        assert isinstance(self.scanner, AlphaMarketScanner)
        scanner = self.scanner
        self.scanner = CalibratedAlphaMarketScanner(
            market_data=scanner.market_data,
            strategies=scanner.strategies,
            trend_engine=scanner.trend_engine,
            chart_engine=scanner.chart_engine,
            scorer=scanner.scorer,
            composite_engine=scanner.composite_engine,
            market_clock=scanner.market_clock,
            max_concurrency=scanner.max_concurrency,
            symbol_timeout_seconds=scanner.symbol_timeout_seconds,
            settings=scanner.settings,
            alpha=self.alpha,
        )


def build_calibrated_alpha_scanner(
    market_data: MarketDataProvider,
    settings: Settings,
    alpha: AlphaIntelligenceBrain,
) -> CalibratedAlphaMarketScanner:
    scanner = build_alpha_scanner(market_data, settings, alpha)
    return CalibratedAlphaMarketScanner(
        market_data=scanner.market_data,
        strategies=scanner.strategies,
        trend_engine=scanner.trend_engine,
        chart_engine=scanner.chart_engine,
        scorer=scanner.scorer,
        composite_engine=scanner.composite_engine,
        market_clock=scanner.market_clock,
        max_concurrency=scanner.max_concurrency,
        symbol_timeout_seconds=scanner.symbol_timeout_seconds,
        settings=scanner.settings,
        alpha=alpha,
    )
