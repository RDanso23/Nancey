from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from app.adapters.market_data.base import MarketDataProvider
from app.config import Settings
from app.domain.enums import SignalDirection
from app.domain.schemas import CompositeOpportunity, utc_now
from app.services.alpha_brain import AlphaIntelligenceBrain, SetupStats
from app.services.alpha_scanner import AlphaMarketScanner, build_alpha_scanner
from app.services.alpha_traders import AlphaReplayTrader


class ShadowLearningAlphaBrain(AlphaIntelligenceBrain):
    """Learn from matured rejected/watch setups without risking capital.

    Shadow outcomes are only recorded after their configured future window has elapsed.
    They are kept separate from executed-trade statistics and receive a smaller Bayesian
    weight in the calibrated gate, so simulated observations cannot masquerade as fills.
    """

    def __init__(self, settings: Settings):
        super().__init__(settings)
        self.shadow_setup_stats: dict[str, SetupStats] = defaultdict(SetupStats)
        self.shadow_strategy_stats: dict[str, SetupStats] = defaultdict(SetupStats)
        self._learned_shadow_outcomes: set[str] = set()
        self.shadow_outcomes_recorded = 0

    def reset_learning(self) -> None:
        super().reset_learning()
        self.shadow_setup_stats.clear()
        self.shadow_strategy_stats.clear()
        self._learned_shadow_outcomes.clear()
        self.shadow_outcomes_recorded = 0

    def record_shadow_outcome(
        self,
        *,
        observation_id: str,
        fingerprint: str,
        strategy: str,
        outcome_r: float,
    ) -> bool:
        if observation_id in self._learned_shadow_outcomes:
            return False
        self._learned_shadow_outcomes.add(observation_id)
        bounded_r = max(-1.0, min(3.0, float(outcome_r)))
        self._update(self.shadow_setup_stats[fingerprint], bounded_r)
        self._update(self.shadow_strategy_stats[strategy], bounded_r)
        self.shadow_outcomes_recorded += 1
        return True

    def status(self, account: Any | None = None) -> dict[str, Any]:
        payload = super().status(account)
        ranked = sorted(
            (
                {
                    "setup": key,
                    "sample_size": stats.sample_size,
                    "win_rate": round(stats.win_rate, 3),
                    "expectancy_r": round(stats.expectancy_r, 3),
                    "profit_factor": round(stats.profit_factor, 2),
                }
                for key, stats in self.shadow_setup_stats.items()
                if stats.sample_size
            ),
            key=lambda item: (item["expectancy_r"], item["sample_size"]),
            reverse=True,
        )
        payload["shadow_learning"] = {
            "outcomes_recorded": self.shadow_outcomes_recorded,
            "setup_fingerprints": len(self.shadow_setup_stats),
            "strategy_groups": len(self.shadow_strategy_stats),
            "top_setups": ranked[:10],
            "policy": (
                "past-only matured observations; separate from executed trades and lower-weighted"
            ),
        }
        return payload


@dataclass(slots=True)
class ShadowObservation:
    observation_id: str
    symbol: str
    fingerprint: str
    strategy: str
    direction: SignalDirection
    entry_price: float
    stop_distance_pct: float
    transaction_cost_r: float
    observed_at: datetime
    due_at: datetime


class CalibratedAlphaMarketScanner(AlphaMarketScanner):
    """Conservative Alpha gate with EV calibration and past-only shadow learning.

    The original Alpha layer remains responsible for market structure, public catalysts,
    true relative strength and baseline EV checks. This layer adds a lower cold-start prior,
    the actual partial/runner payoff assumption, faster past-only circuit breakers, and a
    lower-weight shadow evidence stream. None of these mechanisms expands hard risk.
    """

    MODEL_VERSION = "alpha-calibrated-v2-shadow"

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calibration_assessments = 0
        self.calibration_passes = 0
        self.calibration_rejections: Counter[str] = Counter()
        self._shadow_pending: dict[str, ShadowObservation] = {}
        self._shadow_last_registered: dict[tuple[str, str], datetime] = {}
        self.shadow_registered = 0
        self.shadow_settled = 0
        self.shadow_dropped = 0

    @staticmethod
    def _clamp(value: float, low: float, high: float) -> float:
        return max(low, min(high, value))

    def _now(self) -> datetime:
        current_time = getattr(self.market_data, "current_time", None)
        return current_time() if callable(current_time) else utc_now()

    async def scan_snapshot(self, *args, **kwargs):
        await self._settle_shadow_observations()
        return await super().scan_snapshot(*args, **kwargs)

    def _register_shadow(
        self,
        opportunity: CompositeOpportunity,
        fingerprint: str,
        stop_distance_pct: float,
        transaction_cost_r: float,
    ) -> None:
        if not self.settings.nancy_alpha_shadow_learning_enabled:
            return
        if not isinstance(self.alpha, ShadowLearningAlphaBrain):
            return
        observed_at = opportunity.quote.timestamp
        key = (opportunity.symbol, fingerprint)
        previous = self._shadow_last_registered.get(key)
        cooldown = timedelta(minutes=self.settings.nancy_alpha_shadow_cooldown_minutes)
        if previous is not None and observed_at - previous < cooldown:
            return
        if opportunity.quote.last <= 0 or stop_distance_pct <= 0:
            return

        due_at = observed_at + timedelta(minutes=self.settings.nancy_alpha_shadow_horizon_minutes)
        observation_id = (
            f"{opportunity.symbol}:{fingerprint}:{observed_at.isoformat()}"
        )
        self._shadow_pending[observation_id] = ShadowObservation(
            observation_id=observation_id,
            symbol=opportunity.symbol,
            fingerprint=fingerprint,
            strategy=opportunity.strategy,
            direction=opportunity.direction,
            entry_price=float(opportunity.quote.ask or opportunity.quote.last),
            stop_distance_pct=float(stop_distance_pct),
            transaction_cost_r=float(transaction_cost_r),
            observed_at=observed_at,
            due_at=due_at,
        )
        self._shadow_last_registered[key] = observed_at
        self.shadow_registered += 1

    async def _settle_shadow_observations(self) -> None:
        if not self._shadow_pending or not isinstance(self.alpha, ShadowLearningAlphaBrain):
            return
        now = self._now()
        max_age = timedelta(
            minutes=max(
                self.settings.nancy_alpha_shadow_horizon_minutes * 4,
                self.settings.nancy_alpha_shadow_horizon_minutes + 30,
            )
        )
        matured = [
            observation
            for observation in self._shadow_pending.values()
            if observation.due_at <= now
        ]
        for observation in matured:
            try:
                quote = await self.market_data.get_quote(observation.symbol)
                if quote.last <= 0 or quote.timestamp < observation.due_at:
                    if now - observation.due_at > max_age:
                        self._shadow_pending.pop(observation.observation_id, None)
                        self.shadow_dropped += 1
                    continue
                bearish = observation.direction in {
                    SignalDirection.SHORT,
                    SignalDirection.LONG_PUT,
                    SignalDirection.DEBIT_PUT_SPREAD,
                }
                direction = -1.0 if bearish else 1.0
                risk_dollars = max(
                    observation.entry_price * observation.stop_distance_pct,
                    0.01,
                )
                raw_r = (
                    direction * (quote.last - observation.entry_price) / risk_dollars
                    - observation.transaction_cost_r
                )
                self.alpha.record_shadow_outcome(
                    observation_id=observation.observation_id,
                    fingerprint=observation.fingerprint,
                    strategy=observation.strategy,
                    outcome_r=raw_r,
                )
                self._shadow_pending.pop(observation.observation_id, None)
                self.shadow_settled += 1
            except Exception:  # noqa: BLE001 - shadow evidence must never block trading
                if now - observation.due_at > max_age:
                    self._shadow_pending.pop(observation.observation_id, None)
                    self.shadow_dropped += 1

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

    def _shadow_negative(self, stats: SetupStats | None) -> bool:
        if not stats:
            return False
        return bool(
            stats.sample_size >= self.settings.nancy_alpha_shadow_negative_min_samples
            and stats.expectancy_r <= self.settings.nancy_alpha_shadow_negative_expectancy_r
            and stats.profit_factor < self.settings.nancy_alpha_shadow_negative_max_profit_factor
        )

    def _reject(self, opportunity: CompositeOpportunity, reason: str) -> bool:
        assessment = self.alpha.last_assessments.get(opportunity.symbol)
        if assessment is not None:
            assessment.allowed = False
            assessment.reason = reason
            self.alpha.last_assessments[opportunity.symbol] = assessment
        self.calibration_rejections[reason] += 1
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
        self._register_shadow(
            opportunity,
            assessment.fingerprint,
            assessment.stop_distance_pct,
            assessment.transaction_cost_r,
        )

        feature = self.alpha.features.get(opportunity.symbol, {})
        catalyst = self.alpha.catalyst_context(
            opportunity.symbol,
            opportunity.direction,
            opportunity.quote.timestamp,
        )
        setup = self.alpha.setup_stats.get(assessment.fingerprint)
        strategy = self.alpha.strategy_stats.get(opportunity.strategy)
        shadow_setup = None
        shadow_strategy = None
        if isinstance(self.alpha, ShadowLearningAlphaBrain):
            shadow_setup = self.alpha.shadow_setup_stats.get(assessment.fingerprint)
            shadow_strategy = self.alpha.shadow_strategy_stats.get(opportunity.strategy)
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

        shadow_min = self.settings.nancy_alpha_shadow_min_samples
        shadow_weight = self.settings.nancy_alpha_shadow_max_probability_weight
        if shadow_strategy and shadow_strategy.sample_size >= shadow_min:
            posterior = (shadow_strategy.wins + p * prior_strength) / (
                shadow_strategy.sample_size + prior_strength
            )
            weight = min(shadow_weight * 0.7, shadow_strategy.sample_size / 200)
            p = p * (1.0 - weight) + posterior * weight
            p += self._clamp(shadow_strategy.expectancy_r, -0.5, 0.5) * 0.025
        if shadow_setup and shadow_setup.sample_size >= shadow_min:
            posterior = (shadow_setup.wins + p * prior_strength) / (
                shadow_setup.sample_size + prior_strength
            )
            weight = min(shadow_weight, shadow_setup.sample_size / 120)
            p = p * (1.0 - weight) + posterior * weight
            p += self._clamp(shadow_setup.expectancy_r, -0.5, 0.5) * 0.04

        p = self._clamp(p, 0.10, 0.72)

        has_shadow_evidence = bool(
            (shadow_setup and shadow_setup.sample_size >= shadow_min)
            or (shadow_strategy and shadow_strategy.sample_size >= shadow_min)
        )
        cold_start = (
            (setup is None or setup.sample_size < 3)
            and (strategy is None or strategy.sample_size < 4)
            and not has_shadow_evidence
        )

        effective_reward_r = self.settings.nancy_alpha_calibrated_effective_reward_r
        if cold_start and not has_verified_catalyst:
            effective_reward_r = min(
                effective_reward_r,
                float(
                    getattr(
                        self.settings,
                        "nancy_alpha_calibrated_cold_start_reward_r",
                        0.85,
                    )
                ),
            )

        expected_r = (
            p * effective_reward_r
            - (1.0 - p)
            - float(assessment.transaction_cost_r)
        )
        assessment.win_probability = round(p, 4)
        assessment.expected_value_r = round(expected_r, 4)
        if cold_start and not has_verified_catalyst:
            if opportunity.score < self.settings.nancy_alpha_cold_start_min_score:
                return self._reject(
                    opportunity,
                    "calibrated cold-start score below evidence threshold",
                )
            if relative_15 < self.settings.nancy_alpha_cold_start_min_relative_strength_15m:
                return self._reject(
                    opportunity,
                    "calibrated cold-start 15m relative strength too weak",
                )
            if relative_5 < self.settings.nancy_alpha_cold_start_min_relative_strength_5m:
                return self._reject(
                    opportunity,
                    "calibrated cold-start 5m relative strength too weak",
                )

        negative_setup = self._early_negative_setup(setup)
        negative_strategy = self._early_negative_strategy(strategy)
        negative_shadow_setup = self._shadow_negative(shadow_setup)
        negative_shadow_strategy = self._shadow_negative(shadow_strategy)
        evidence_override = bool(
            has_verified_catalyst
            and opportunity.score >= self.settings.nancy_alpha_negative_learning_override_score
            and expected_r >= self.settings.nancy_alpha_negative_learning_override_expected_r
        )
        if negative_setup and not evidence_override:
            return self._reject(
                opportunity,
                "past-only fast circuit breaker: negative setup fingerprint",
            )
        if negative_strategy and not evidence_override:
            return self._reject(
                opportunity,
                "past-only fast circuit breaker: negative strategy",
            )
        if (negative_shadow_setup or negative_shadow_strategy) and not evidence_override:
            return self._reject(
                opportunity,
                "past-only shadow circuit breaker: negative matured setup evidence",
            )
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
            "shadow": {
                "enabled": self.settings.nancy_alpha_shadow_learning_enabled,
                "registered": self.shadow_registered,
                "settled": self.shadow_settled,
                "pending": len(self._shadow_pending),
                "dropped": self.shadow_dropped,
                "horizon_minutes": self.settings.nancy_alpha_shadow_horizon_minutes,
            },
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
