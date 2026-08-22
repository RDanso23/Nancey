from __future__ import annotations

from collections import defaultdict
from typing import Any, ClassVar

from app.adapters.market_data.base import MarketDataProvider
from app.config import Settings
from app.domain.schemas import AccountSnapshot, CompositeOpportunity, TradeApproval
from app.services.alpha_discovery import (
    DiscoveryAlphaBrain,
    DiscoveryAlphaMarketScanner,
    DiscoveryAlphaPaperTrader,
    DiscoveryAlphaReplayTrader,
    DiscoveryRiskManager,
    EdgeProfile,
    EdgeStats,
    build_discovery_alpha_scanner,
)


class AlphaProfitV4Brain(DiscoveryAlphaBrain):
    """Profit-focused V4 layer.

    V4 makes Nancy more aggressive only when evidence is stronger. Offline/after-hours
    research is deliberately isolated from champion promotion and executed-trade counts.
    """

    MODEL_VERSION = "alpha-profit-v4"

    POSITIVE: ClassVar[dict[str, int]] = {
        **DiscoveryAlphaBrain.POSITIVE,
        "raises full-year guidance": 30,
        "raises revenue guidance": 30,
        "earnings beat": 25,
        "revenue beat": 24,
        "margin expansion": 20,
        "new contract": 24,
        "major contract": 28,
        "acquisition": 20,
        "buyback": 18,
        "share buyback": 18,
        "price target raised": 18,
        "initiated at buy": 18,
        "approved": 20,
    }
    NEGATIVE: ClassVar[dict[str, int]] = {
        **DiscoveryAlphaBrain.NEGATIVE,
        "earnings miss": 26,
        "revenue miss": 24,
        "guidance withdrawn": 32,
        "price target cut": 18,
        "downgraded to": 20,
        "accounting issue": 30,
        "restatement": 32,
        "subpoena": 24,
        "cyber incident": 22,
        "data breach": 24,
        "going concern": 40,
    }

    def __init__(self, settings: Settings):
        super().__init__(settings)
        self.offline_setup_stats: dict[str, EdgeStats] = defaultdict(EdgeStats)
        self.offline_strategy_stats: dict[str, EdgeStats] = defaultdict(EdgeStats)
        self._offline_seen: set[str] = set()
        self.offline_research_observations = 0
        self.entry_quality_rejections = 0
        self.extended_trade_approvals = 0

    def reset_learning(self) -> None:
        super().reset_learning()
        self.offline_setup_stats.clear()
        self.offline_strategy_stats.clear()
        self._offline_seen.clear()
        self.offline_research_observations = 0
        self.entry_quality_rejections = 0
        self.extended_trade_approvals = 0

    def record_offline_research(
        self,
        *,
        observation_id: str,
        fingerprint: str,
        strategy: str,
        outcome_r: float,
        mfe_r: float,
        mae_r: float,
    ) -> bool:
        """Record completed-bar research without pretending it was a paper/live fill."""
        if observation_id in self._offline_seen:
            return False
        self._offline_seen.add(observation_id)
        if len(self._offline_seen) > 50_000:
            # Research evidence is advisory. Bound memory instead of risking runtime stability.
            self._offline_seen.clear()
            self._offline_seen.add(observation_id)
        kwargs = {
            "outcome_r": outcome_r,
            "mfe_r": mfe_r,
            "mae_r": mae_r,
            "weight": 0.25,
            "executed": False,
            "holding_minutes": 0.0,
        }
        self.offline_setup_stats[fingerprint].add(**kwargs)
        self.offline_strategy_stats[strategy].add(**kwargs)
        self.offline_research_observations += 1
        return True

    def offline_profile_for(self, fingerprint: str, strategy: str) -> EdgeProfile:
        setup = self.offline_setup_stats.get(fingerprint)
        if setup and setup.sample_size >= 20:
            return self._profile(f"offline:{fingerprint}", setup)
        return self._profile(
            f"offline:{strategy}",
            self.offline_strategy_stats.get(strategy) or EdgeStats(),
        )

    def entry_quality_score(
        self,
        opportunity: CompositeOpportunity,
        assessment=None,
    ) -> int:
        assessment = assessment or self.last_assessments.get(opportunity.symbol)
        feature = self.features.get(opportunity.symbol, {})
        entry = float(getattr(assessment, "entry_price", 0.0) or opportunity.quote.ask or opportunity.quote.last)
        vwap = float(feature.get("vwap") or opportunity.vwap or 0.0)
        support = float(feature.get("support") or opportunity.support or 0.0)
        resistance = float(feature.get("resistance") or opportunity.resistance or 0.0)
        mom5 = float(feature.get("mom5") or 0.0)
        mom15 = float(feature.get("mom15") or 0.0)
        volume_accel = float(feature.get("volume_accel") or 1.0)
        rs15 = float(feature.get("relative_strength_15m") or 0.0)

        score = 50.0
        score += max(-10.0, min(12.0, mom5 * 1200.0))
        score += max(-8.0, min(10.0, mom15 * 500.0))
        score += max(0.0, min(10.0, (volume_accel - 1.0) * 10.0))
        score += max(-6.0, min(8.0, rs15 * 1000.0))
        score += min(6.0, max(0.0, opportunity.independent_confirmation_count - 2) * 2.0)

        if vwap > 0 and entry > 0:
            distance = (entry - vwap) / entry
            if -0.003 <= distance <= 0.008:
                score += 8.0
            elif distance > 0.018:
                score -= min(18.0, distance * 500.0)
            elif distance < -0.008:
                score -= 8.0
        if support > 0 and entry > support:
            support_distance = (entry - support) / entry
            if 0.004 <= support_distance <= 0.025:
                score += 5.0
        if resistance > 0 and entry > resistance:
            breakout_extension = (entry - resistance) / entry
            if breakout_extension <= 0.008 and volume_accel >= 1.2:
                score += 7.0
            elif breakout_extension > 0.018:
                score -= 10.0

        if assessment is not None:
            score += min(10.0, float(assessment.catalyst_aligned_score) / 10.0)
            score -= min(20.0, float(assessment.catalyst_adverse_score) / 4.0)
        return int(max(0, min(100, round(score))))

    def rank_assessment(
        self,
        opportunity: CompositeOpportunity,
        assessment,
        profile: EdgeProfile,
    ) -> tuple[float, float]:
        probability, _ = super().rank_assessment(opportunity, assessment, profile)
        quality = self.entry_quality_score(opportunity, assessment)
        probability += max(-0.055, min(0.045, (quality - 55.0) / 700.0))

        offline = self.offline_profile_for(assessment.fingerprint, opportunity.strategy)
        if offline.sample_size >= 40:
            # Completed-bar research may warn strongly, but may only modestly boost entries.
            if offline.expectancy_r < -0.05 and offline.profit_factor < 0.85:
                probability -= min(0.05, abs(offline.expectancy_r) * 0.12)
            elif offline.expectancy_r > 0.08 and offline.profit_factor >= 1.20:
                probability += min(0.012, offline.expectancy_r * 0.03)

        probability = self._clamp(probability, 0.10, 0.74)
        reward_r = min(
            1.65,
            float(
                getattr(
                    self.settings,
                    "nancy_alpha_calibrated_cold_start_reward_r",
                    0.85,
                )
            ),
        )
        if (
            profile.sample_size >= int(
                self._cfg(
                    self.settings,
                    "nancy_alpha_discovery_challenger_samples",
                    15,
                )
            )
            and profile.executed_samples >= int(
                self._cfg(
                    self.settings,
                    "nancy_alpha_discovery_challenger_min_executed_samples",
                    3,
                )
            )
        ):
            reward_r = self._clamp(
                profile.partial_r * 0.45 + profile.runner_r * 0.55,
                1.2,
                2.6,
            )
        expected_r = probability * reward_r - (1.0 - probability) - float(
            assessment.transaction_cost_r
        )
        return round(probability, 4), round(expected_r, 4)

    def position_fraction(
        self,
        opportunity: CompositeOpportunity,
        profile: EdgeProfile,
        win_probability: float,
        expected_r: float,
    ) -> float:
        base = super().position_fraction(opportunity, profile, win_probability, expected_r)
        if (
            profile.state == "champion"
            and opportunity.high_conviction_candidate
            and profile.executed_samples
            >= int(getattr(self.settings, "nancy_v4_elite_champion_min_executed_samples", 30))
            and profile.expectancy_r >= 0.15
            and profile.profit_factor >= 1.50
            and win_probability >= 0.55
            and expected_r >= 0.30
        ):
            return max(base, 0.65)
        if (
            profile.state == "champion"
            and profile.executed_samples
            >= int(getattr(self.settings, "nancy_v4_champion_min_executed_samples", 20))
            and profile.expectancy_r >= 0.10
            and profile.profit_factor >= 1.30
        ):
            return max(base, 0.42)
        return base

    def eligible_for_extended_trade(self, opportunity: CompositeOpportunity) -> tuple[bool, str]:
        assessment = self.last_assessments.get(opportunity.symbol)
        if assessment is None:
            return False, "missing V4 assessment"
        profile = self.profile_for(assessment.fingerprint, opportunity.strategy)
        if profile.state != "champion":
            return False, "setup is not a champion"
        if profile.executed_samples < int(
            getattr(self.settings, "nancy_v4_champion_min_executed_samples", 20)
        ):
            return False, "champion lacks executed-trade depth"
        if profile.expectancy_r < float(
            getattr(self.settings, "nancy_v4_extended_min_expectancy_r", 0.10)
        ):
            return False, "champion expectancy below V4 extension threshold"
        if profile.profit_factor < float(
            getattr(self.settings, "nancy_v4_extended_min_profit_factor", 1.30)
        ):
            return False, "champion profit factor below V4 extension threshold"
        if assessment.expected_value_r < float(
            getattr(self.settings, "nancy_v4_extended_min_expected_value_r", 0.20)
        ):
            return False, "trade EV below V4 extension threshold"
        if assessment.win_probability < float(
            getattr(self.settings, "nancy_v4_extended_min_win_probability", 0.52)
        ):
            return False, "trade probability below V4 extension threshold"
        if opportunity.risk_meter > int(
            getattr(self.settings, "nancy_v4_extended_max_risk_meter", 30)
        ):
            return False, "risk meter too high for V4 extension"
        if opportunity.conflicting_signals:
            return False, "signal conflict blocks V4 extension"
        return True, "proven champion edge qualifies for adaptive trade budget"

    def strategy_evolution_snapshot(self) -> dict[str, Any]:
        setups = [
            self._profile(key, stats)
            for key, stats in self.discovery_setup_stats.items()
            if stats.sample_size
        ]
        offline = [
            self._profile(f"offline:{key}", stats)
            for key, stats in self.offline_strategy_stats.items()
            if stats.sample_size
        ]
        return {
            "champions": [
                item.to_dict()
                for item in sorted(
                    (value for value in setups if value.state == "champion"),
                    key=lambda value: value.rank_score,
                    reverse=True,
                )[:12]
            ],
            "challengers": [
                item.to_dict()
                for item in sorted(
                    (value for value in setups if value.state == "challenger"),
                    key=lambda value: value.rank_score,
                    reverse=True,
                )[:12]
            ],
            "disabled": [
                item.to_dict()
                for item in sorted(
                    (value for value in setups if value.state == "disabled"),
                    key=lambda value: value.rank_score,
                )[:12]
            ],
            "offline_research": [
                item.to_dict()
                for item in sorted(offline, key=lambda value: value.rank_score, reverse=True)[:12]
            ],
            "offline_research_observations": self.offline_research_observations,
            "policy": (
                "offline research can rank and suppress exploration but cannot independently "
                "promote a setup to champion or count as executed-trade proof"
            ),
        }

    def status(self, account: Any | None = None) -> dict[str, Any]:
        payload = super().status(account)
        payload["model_version"] = self.MODEL_VERSION
        payload["v4"] = {
            "aggressive_mode": True,
            "entry_quality_rejections": self.entry_quality_rejections,
            "extended_trade_approvals": self.extended_trade_approvals,
            "offline_research_observations": self.offline_research_observations,
            "strategy_evolution": self.strategy_evolution_snapshot(),
            "adaptive_trade_budget": {
                "normal_trades_per_day": self.settings.nancy_normal_trades_per_day,
                "qualified_champion_max_trades_per_day": int(
                    getattr(self.settings, "nancy_v4_max_qualified_trades_per_day", 8)
                ),
                "policy": (
                    "trades beyond the normal budget require proven champion edge; "
                    "hard loss, exposure, concentration and correlation controls still win"
                ),
            },
        }
        return payload


class AlphaProfitV4MarketScanner(DiscoveryAlphaMarketScanner):
    MODEL_VERSION = "alpha-profit-v4"

    @property
    def v4_alpha(self) -> AlphaProfitV4Brain:
        assert isinstance(self.alpha, AlphaProfitV4Brain)
        return self.alpha

    def _profit_quality_pass(self, opportunity: CompositeOpportunity) -> bool:
        if not super()._profit_quality_pass(opportunity):
            return False
        assessment = self.alpha.last_assessments.get(opportunity.symbol)
        if assessment is None:
            return False
        profile = self.v4_alpha.profile_for(assessment.fingerprint, opportunity.strategy)
        quality = self.v4_alpha.entry_quality_score(opportunity, assessment)
        minimum = int(getattr(self.settings, "nancy_v4_min_entry_quality", 60))
        if profile.state == "champion":
            minimum = int(getattr(self.settings, "nancy_v4_champion_min_entry_quality", 52))
        if quality < minimum:
            self.v4_alpha.entry_quality_rejections += 1
            return self._discovery_reject(
                opportunity,
                f"Alpha Profit V4 entry quality {quality} below {minimum}",
            )
        offline = self.v4_alpha.offline_profile_for(
            assessment.fingerprint,
            opportunity.strategy,
        )
        if offline.sample_size >= 60 and offline.expectancy_r <= -0.08 and offline.profit_factor < 0.75:
            self.v4_alpha.entry_quality_rejections += 1
            return self._discovery_reject(
                opportunity,
                "Alpha Profit V4 after-hours research found persistent negative setup behavior",
            )
        opportunity.approval_reasons.append(f"Alpha Profit V4 entry quality {quality}/100 passed")
        self.discovery_priorities[opportunity.symbol] = self.discovery_priorities.get(
            opportunity.symbol, 0.0
        ) + quality
        return True

    async def settle_shadow_research(self) -> None:
        await self._settle_shadow_observations()

    def calibration_status(self) -> dict[str, object]:
        payload = super().calibration_status()
        payload["model_version"] = self.MODEL_VERSION
        payload["strategy_evolution"] = self.v4_alpha.strategy_evolution_snapshot()
        return payload


class AlphaProfitV4RiskManager(DiscoveryRiskManager):
    """Adaptive trade frequency for proven champions without relaxing portfolio hard stops."""

    def __init__(self, settings: Settings, alpha: AlphaProfitV4Brain):
        super().__init__(settings)
        self.alpha = alpha

    def approve_trade(
        self,
        account: AccountSnapshot,
        positions,
        opportunity,
        stop_distance_pct: float,
        trades_today: int = 0,
        system_blockers: list[str] | None = None,
    ) -> TradeApproval:
        normal_cap = int(self.settings.nancy_normal_trades_per_day)
        v4_cap = max(
            normal_cap,
            int(getattr(self.settings, "nancy_v4_max_qualified_trades_per_day", 8)),
        )
        if normal_cap <= trades_today < v4_cap:
            eligible, reason = self.alpha.eligible_for_extended_trade(opportunity)
            if eligible:
                approval = super().approve_trade(
                    account,
                    positions,
                    opportunity,
                    stop_distance_pct,
                    trades_today=max(0, normal_cap - 1),
                    system_blockers=system_blockers,
                )
                if approval.approved:
                    self.alpha.extended_trade_approvals += 1
                    approval.approval_reasons.append(
                        f"Alpha Profit V4 adaptive trade {trades_today + 1}/{v4_cap}: {reason}"
                    )
                return approval
        return super().approve_trade(
            account,
            positions,
            opportunity,
            stop_distance_pct,
            trades_today,
            system_blockers,
        )


class AlphaProfitV4PaperTrader(DiscoveryAlphaPaperTrader):
    """Paper trader using V4 scanner/alpha/risk while inherited execution remains authoritative."""


class AlphaProfitV4ReplayTrader(DiscoveryAlphaReplayTrader):
    """Replay trader using the same V4 decision layer as paper trading."""

    def _configure_engines(self, config, starting_clock=None) -> None:
        super()._configure_engines(config, starting_clock)
        self.scanner = build_v4_alpha_scanner(self.market_data, self.settings, self.alpha)

        # V4 replay must evaluate freshness against simulated historical time,
        # never the real wall clock.
        self.scanner.composite_engine.now_provider = self.market_data.current_time

        # Historical bid/ask is modeled from completed 1-minute bars, so the
        # replay quote freshness window must tolerate that completed-bar delay.
        self.scanner.composite_engine.freshness_thresholds["quotes"] = 90.0

        assert isinstance(self.alpha, AlphaProfitV4Brain)
        self.risk = AlphaProfitV4RiskManager(self.settings, self.alpha)


def build_v4_alpha_scanner(
    market_data: MarketDataProvider,
    settings: Settings,
    alpha: AlphaProfitV4Brain,
) -> AlphaProfitV4MarketScanner:
    scanner = build_discovery_alpha_scanner(market_data, settings, alpha)
    return AlphaProfitV4MarketScanner(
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
