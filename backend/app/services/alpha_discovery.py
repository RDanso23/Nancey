from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from math import log1p, sqrt
from types import MethodType
from typing import Any

import httpx

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.adapters.market_data.base import MarketDataProvider
from app.adapters.market_data.replay import HistoricalReplayProvider
from app.config import Settings
from app.domain.chart import ChartIntelligenceEngine
from app.domain.composite import CompositeOpportunityEngine
from app.domain.enums import SignalDirection, TradingMode
from app.domain.provenance import InformationProvenanceEngine
from app.domain.risk import RiskManager
from app.domain.schemas import (
    AccountSnapshot,
    Bar,
    CompositeOpportunity,
    ReplayPracticeConfig,
    TradeApproval,
    TradeJournalEntry,
    utc_now,
)
from app.domain.scoring import OpportunityScorer
from app.domain.strategies import StrategyRegistry
from app.domain.trend import TrendIntelligenceEngine
from app.services.alpha_brain import AlphaAssessment
from app.services.alpha_calibration import (
    CalibratedAlphaMarketScanner,
    CalibratedAlphaReplayTrader,
    ShadowLearningAlphaBrain,
)
from app.services.alpha_scanner import build_alpha_scanner
from app.services.alpha_traders import AlphaPaperTrader
from app.services.market_clock import EASTERN
from app.services.replay_session import ReplayPracticeTrader

DISCOVERY_SYMBOLS = [
    "AAPL",
    "AMD",
    "AMZN",
    "ARM",
    "AVGO",
    "BAC",
    "COIN",
    "CRWD",
    "GOOGL",
    "INTC",
    "IWM",
    "JPM",
    "LLY",
    "META",
    "MSFT",
    "MU",
    "NFLX",
    "NVDA",
    "ORCL",
    "PANW",
    "PLTR",
    "QCOM",
    "QQQ",
    "SMCI",
    "SPY",
    "TSM",
    "TSLA",
    "WMT",
    "XLE",
    "XLF",
]


@dataclass(slots=True)
class EdgeStats:
    """Cost-adjusted outcome statistics used by the setup miner.

    Executed fills receive more evidence weight than shadow outcomes, while raw sample
    counts stay separate so simulated evidence can never masquerade as real trades.
    """

    sample_size: int = 0
    executed_samples: int = 0
    shadow_samples: int = 0
    effective_weight: float = 0.0
    weighted_wins: float = 0.0
    weighted_sum_r: float = 0.0
    weighted_gross_win_r: float = 0.0
    weighted_gross_loss_r: float = 0.0
    weighted_mfe_r: float = 0.0
    weighted_mae_r: float = 0.0
    weighted_holding_minutes: float = 0.0
    outcomes: deque[float] = field(default_factory=lambda: deque(maxlen=500))
    mfes: deque[float] = field(default_factory=lambda: deque(maxlen=500))
    maes: deque[float] = field(default_factory=lambda: deque(maxlen=500))
    holding_minutes: deque[float] = field(default_factory=lambda: deque(maxlen=500))

    def add(
        self,
        *,
        outcome_r: float,
        mfe_r: float,
        mae_r: float,
        weight: float,
        executed: bool,
        holding_minutes: float = 0.0,
    ) -> None:
        outcome_r = max(-1.5, min(5.0, float(outcome_r)))
        mfe_r = max(0.0, min(8.0, float(mfe_r)))
        mae_r = min(0.0, max(-2.0, float(mae_r)))
        weight = max(0.05, float(weight))
        self.sample_size += 1
        self.executed_samples += int(executed)
        self.shadow_samples += int(not executed)
        self.effective_weight += weight
        self.weighted_wins += weight if outcome_r > 0 else 0.0
        self.weighted_sum_r += outcome_r * weight
        if outcome_r > 0:
            self.weighted_gross_win_r += outcome_r * weight
        elif outcome_r < 0:
            self.weighted_gross_loss_r += abs(outcome_r) * weight
        self.weighted_mfe_r += mfe_r * weight
        self.weighted_mae_r += mae_r * weight
        self.weighted_holding_minutes += max(0.0, holding_minutes) * weight
        self.outcomes.append(outcome_r)
        self.mfes.append(mfe_r)
        self.maes.append(mae_r)
        if holding_minutes > 0:
            self.holding_minutes.append(holding_minutes)

    @property
    def win_rate(self) -> float:
        return self.weighted_wins / self.effective_weight if self.effective_weight else 0.0

    @property
    def expectancy_r(self) -> float:
        return self.weighted_sum_r / self.effective_weight if self.effective_weight else 0.0

    @property
    def profit_factor(self) -> float:
        if self.weighted_gross_loss_r:
            return self.weighted_gross_win_r / self.weighted_gross_loss_r
        return 99.0 if self.weighted_gross_win_r else 0.0

    @property
    def average_mfe_r(self) -> float:
        return self.weighted_mfe_r / self.effective_weight if self.effective_weight else 0.0

    @property
    def average_mae_r(self) -> float:
        return self.weighted_mae_r / self.effective_weight if self.effective_weight else 0.0

    @property
    def average_holding_minutes(self) -> float:
        return (
            self.weighted_holding_minutes / self.effective_weight
            if self.effective_weight
            else 0.0
        )

    @property
    def top_winner_dependency(self) -> float:
        positives = sorted((value for value in self.outcomes if value > 0), reverse=True)
        total = sum(positives)
        return positives[0] / total if positives and total > 0 else 1.0

    def quantile(self, values: deque[float], q: float, default: float) -> float:
        if not values:
            return default
        ordered = sorted(values)
        index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * q)))
        return float(ordered[index])


@dataclass(slots=True)
class EdgeProfile:
    key: str
    state: str
    sample_size: int
    executed_samples: int
    shadow_samples: int
    win_rate: float
    lower_win_probability: float
    expectancy_r: float
    profit_factor: float
    average_mfe_r: float
    average_mae_r: float
    top_winner_dependency: float
    partial_r: float
    runner_r: float
    stop_fraction_r: float
    time_stop_minutes: float
    rank_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "state": self.state,
            "sample_size": self.sample_size,
            "executed_samples": self.executed_samples,
            "shadow_samples": self.shadow_samples,
            "win_rate": round(self.win_rate, 4),
            "lower_win_probability": round(self.lower_win_probability, 4),
            "expectancy_r": round(self.expectancy_r, 4),
            "profit_factor": round(self.profit_factor, 3),
            "average_mfe_r": round(self.average_mfe_r, 3),
            "average_mae_r": round(self.average_mae_r, 3),
            "top_winner_dependency": round(self.top_winner_dependency, 3),
            "partial_r": round(self.partial_r, 2),
            "runner_r": round(self.runner_r, 2),
            "stop_fraction_r": round(self.stop_fraction_r, 2),
            "time_stop_minutes": round(self.time_stop_minutes, 1),
            "rank_score": round(self.rank_score, 2),
        }


class DiscoveryAlphaBrain(ShadowLearningAlphaBrain):
    """Alpha Discovery V3: setup miner, champion/challenger registry and exit learner."""

    MODEL_VERSION = "alpha-discovery-v3"

    def __init__(self, settings: Settings):
        super().__init__(settings)
        self.discovery_setup_stats: dict[str, EdgeStats] = defaultdict(EdgeStats)
        self.discovery_strategy_stats: dict[str, EdgeStats] = defaultdict(EdgeStats)
        self.discovery_global = EdgeStats()
        self._discovery_executed_ids: set[str] = set()

    @staticmethod
    def _cfg(settings: Settings, name: str, default: Any) -> Any:
        return getattr(settings, name, default)

    def reset_learning(self) -> None:
        super().reset_learning()
        self.discovery_setup_stats.clear()
        self.discovery_strategy_stats.clear()
        self.discovery_global = EdgeStats()
        self._discovery_executed_ids.clear()

    def record_trade(self, entry: TradeJournalEntry) -> None:
        already_seen = entry.id in self._learned_trades
        super().record_trade(entry)
        if already_seen or entry.id not in self._learned_trades:
            return
        if entry.id in self._discovery_executed_ids:
            return
        outcome_r = self._journal_r(entry)
        if outcome_r is None:
            return
        self._discovery_executed_ids.add(entry.id)
        fingerprint = str(
            (entry.scanner_context.get("alpha") or {}).get("fingerprint")
            or f"{entry.setup_type}|legacy"
        )
        risk_dollars = max(float(entry.risk_amount or 0.0), 0.01)
        mfe_r = max(0.0, float(entry.max_favorable_excursion or 0.0) / risk_dollars)
        mae_r = min(0.0, float(entry.max_adverse_excursion or 0.0) / risk_dollars)
        holding_minutes = max(0.0, float(entry.holding_time_seconds or 0.0) / 60.0)
        self._record_discovery(
            fingerprint=fingerprint,
            strategy=entry.setup_type,
            outcome_r=outcome_r,
            mfe_r=mfe_r,
            mae_r=mae_r,
            weight=4.0,
            executed=True,
            holding_minutes=holding_minutes,
        )

    def record_shadow_outcome_extended(
        self,
        *,
        observation_id: str,
        fingerprint: str,
        strategy: str,
        outcome_r: float,
        mfe_r: float,
        mae_r: float,
    ) -> bool:
        recorded = super().record_shadow_outcome(
            observation_id=observation_id,
            fingerprint=fingerprint,
            strategy=strategy,
            outcome_r=outcome_r,
        )
        if recorded:
            self._record_discovery(
                fingerprint=fingerprint,
                strategy=strategy,
                outcome_r=outcome_r,
                mfe_r=mfe_r,
                mae_r=mae_r,
                weight=1.0,
                executed=False,
            )
        return recorded

    def _record_discovery(
        self,
        *,
        fingerprint: str,
        strategy: str,
        outcome_r: float,
        mfe_r: float,
        mae_r: float,
        weight: float,
        executed: bool,
        holding_minutes: float = 0.0,
    ) -> None:
        kwargs = {
            "outcome_r": outcome_r,
            "mfe_r": mfe_r,
            "mae_r": mae_r,
            "weight": weight,
            "executed": executed,
            "holding_minutes": holding_minutes,
        }
        self.discovery_setup_stats[fingerprint].add(**kwargs)
        self.discovery_strategy_stats[strategy].add(**kwargs)
        self.discovery_global.add(**kwargs)

    @staticmethod
    def _clamp(value: float, low: float, high: float) -> float:
        return max(low, min(high, value))

    def _profile(self, key: str, stats: EdgeStats) -> EdgeProfile:
        n = stats.sample_size
        p = stats.win_rate
        if n:
            standard_error = sqrt(max(p * (1.0 - p), 0.01) / max(stats.effective_weight, 1.0))
            lower = self._clamp(p - 1.28 * standard_error, 0.0, 1.0)
        else:
            lower = 0.0

        min_champion = int(self._cfg(self.settings, "nancy_alpha_discovery_champion_samples", 40))
        min_challenger = int(
            self._cfg(self.settings, "nancy_alpha_discovery_challenger_samples", 15)
        )
        min_challenger_executed = int(
            self._cfg(
                self.settings,
                "nancy_alpha_discovery_challenger_min_executed_samples",
                3,
            )
        )
        min_champion_executed = int(
            self._cfg(
                self.settings,
                "nancy_alpha_discovery_champion_min_executed_samples",
                10,
            )
        )
        min_disable = int(self._cfg(self.settings, "nancy_alpha_discovery_disable_samples", 20))

        state = "watch"
        if (
            n >= min_disable
            and stats.expectancy_r <= -0.04
            and stats.profit_factor < 0.90
        ):
            state = "disabled"
        elif (
            n >= min_champion
            and stats.executed_samples >= min_champion_executed
            and stats.expectancy_r >= 0.05
            and stats.profit_factor >= 1.20
            and lower >= 0.38
            and stats.average_mfe_r >= 0.45
            and stats.top_winner_dependency <= 0.35
        ):
            state = "champion"
        elif (
            n >= min_challenger
            and stats.executed_samples >= min_challenger_executed
            and stats.expectancy_r >= 0.015
            and stats.profit_factor >= 1.05
            and lower >= 0.33
        ):
            state = "challenger"

        partial_r = self._clamp(stats.quantile(stats.mfes, 0.50, 1.5) * 0.75, 0.85, 1.8)
        runner_r = self._clamp(stats.quantile(stats.mfes, 0.75, 3.0) * 0.95, 1.6, 4.0)
        adverse = abs(stats.quantile(stats.maes, 0.35, -1.0))
        stop_fraction = self._clamp(adverse * 1.20, 0.55, 1.0)
        time_stop = self._clamp(
            stats.quantile(stats.holding_minutes, 0.75, 120.0),
            45.0,
            180.0,
        )
        rank_score = (
            stats.expectancy_r * 100.0
            + min(stats.profit_factor, 3.0) * 7.5
            + lower * 30.0
            + log1p(n) * 3.0
            - stats.top_winner_dependency * 10.0
        )
        return EdgeProfile(
            key=key,
            state=state,
            sample_size=n,
            executed_samples=stats.executed_samples,
            shadow_samples=stats.shadow_samples,
            win_rate=p,
            lower_win_probability=lower,
            expectancy_r=stats.expectancy_r,
            profit_factor=stats.profit_factor,
            average_mfe_r=stats.average_mfe_r,
            average_mae_r=stats.average_mae_r,
            top_winner_dependency=stats.top_winner_dependency,
            partial_r=partial_r,
            runner_r=max(runner_r, partial_r + 0.5),
            stop_fraction_r=stop_fraction,
            time_stop_minutes=time_stop,
            rank_score=rank_score,
        )

    def profile_for(self, fingerprint: str, strategy: str) -> EdgeProfile:
        setup_stats = self.discovery_setup_stats.get(fingerprint)
        strategy_stats = self.discovery_strategy_stats.get(strategy)
        setup = self._profile(fingerprint, setup_stats or EdgeStats())
        strategy_profile = self._profile(strategy, strategy_stats or EdgeStats())
        min_challenger = int(
            self._cfg(self.settings, "nancy_alpha_discovery_challenger_samples", 15)
        )
        if setup.state == "disabled":
            return setup
        if setup.sample_size >= min_challenger:
            return setup
        return strategy_profile

    def executed_samples_for_fingerprint(self, fingerprint: str) -> int:
        stats = self.discovery_setup_stats.get(fingerprint)
        return int(stats.executed_samples) if stats is not None else 0

    def rank_assessment(
        self,
        opportunity: CompositeOpportunity,
        assessment: AlphaAssessment,
        profile: EdgeProfile,
    ) -> tuple[float, float]:
        feature = self.features.get(opportunity.symbol, {})
        baseline = float(assessment.win_probability)
        if profile.sample_size:
            evidence_probability = max(profile.lower_win_probability, profile.win_rate * 0.85)
            evidence_weight = min(0.45, profile.sample_size / 120.0)
            p = baseline * (1.0 - evidence_weight) + evidence_probability * evidence_weight
            p += self._clamp(profile.expectancy_r, -0.5, 0.5) * 0.08
        else:
            p = baseline
        p += self._clamp(float(feature.get("relative_strength_15m") or 0.0), -0.01, 0.02) * 1.5
        p += self._clamp(float(feature.get("volume_accel") or 1.0) - 1.0, 0.0, 1.5) * 0.012
        if profile.state == "champion":
            p += 0.02
        elif profile.state == "disabled":
            p -= 0.15
        p = self._clamp(p, 0.10, 0.72)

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
            reward_r = self._clamp(profile.partial_r * 0.45 + profile.runner_r * 0.55, 1.2, 2.5)
        expected_r = p * reward_r - (1.0 - p) - float(assessment.transaction_cost_r)
        return round(p, 4), round(expected_r, 4)

    def position_fraction(
        self,
        opportunity: CompositeOpportunity,
        profile: EdgeProfile,
        win_probability: float,
        expected_r: float,
    ) -> float:
        if profile.state == "champion":
            if (
                opportunity.high_conviction_candidate
                and profile.sample_size >= 80
                and profile.expectancy_r >= 0.12
                and profile.profit_factor >= 1.45
                and win_probability >= 0.54
                and expected_r >= 0.28
            ):
                return 0.60
            return 0.38
        if profile.state == "challenger":
            return 0.24
        return 0.12

    def promotion_gate(self) -> dict[str, Any]:
        global_profile = self._profile("global_executed_and_shadow", self.discovery_global)
        champions = [
            self._profile(key, stats)
            for key, stats in self.discovery_setup_stats.items()
            if self._profile(key, stats).state == "champion"
        ]
        min_trades = int(self._cfg(self.settings, "nancy_alpha_promotion_min_executed_trades", 100))
        min_pf = float(self._cfg(self.settings, "nancy_alpha_promotion_min_profit_factor", 1.25))
        min_expectancy = float(
            self._cfg(self.settings, "nancy_alpha_promotion_min_expectancy_r", 0.08)
        )
        max_dependency = float(
            self._cfg(self.settings, "nancy_alpha_promotion_max_top_winner_dependency", 0.35)
        )
        min_champions = int(self._cfg(self.settings, "nancy_alpha_promotion_min_champions", 2))
        checks = {
            "executed_trades": self.discovery_global.executed_samples >= min_trades,
            "positive_after_cost_expectancy": global_profile.expectancy_r >= min_expectancy,
            "profit_factor": global_profile.profit_factor >= min_pf,
            "top_winner_dependency": global_profile.top_winner_dependency <= max_dependency,
            "champion_setups": len(champions) >= min_champions,
            "shadow_research_depth": self.shadow_outcomes_recorded >= 500,
        }
        return {
            "paper_edge_validated": all(checks.values()),
            "checks": checks,
            "thresholds": {
                "min_executed_trades": min_trades,
                "min_expectancy_r": min_expectancy,
                "min_profit_factor": min_pf,
                "max_top_winner_dependency": max_dependency,
                "min_champion_setups": min_champions,
                "min_shadow_outcomes": 500,
            },
            "global_profile": global_profile.to_dict(),
            "champion_setups": sorted(
                (profile.to_dict() for profile in champions),
                key=lambda item: item["rank_score"],
                reverse=True,
            )[:10],
            "policy": "research/paper promotion only; the separate live-trading gate remains authoritative",
        }

    def management_plan(self, managed, quote, bars, now=None):
        plan = super().management_plan(managed, quote, bars, now=now)
        profile = self._profile(
            managed.setup_type,
            self.discovery_strategy_stats.get(managed.setup_type) or EdgeStats(),
        )
        min_challenger = int(
            self._cfg(self.settings, "nancy_alpha_discovery_challenger_samples", 15)
        )
        min_executed = int(
            self._cfg(
                self.settings,
                "nancy_alpha_discovery_challenger_min_executed_samples",
                3,
            )
        )
        if (
            profile.sample_size < min_challenger
            or profile.executed_samples < min_executed
            or profile.state == "disabled"
        ):
            return plan

        risk = max(abs(managed.entry_price - managed.initial_stop_price), managed.entry_price * 0.01)
        learned_stop = managed.entry_price - risk * profile.stop_fraction_r
        plan.stop_price = max(plan.stop_price, learned_stop)
        plan.runner_target_price = managed.entry_price + risk * profile.runner_r
        if not managed.partial_profit_taken and plan.current_r >= profile.partial_r:
            plan.take_partial = True
        now = now or utc_now()
        age_minutes = max(0.0, (now - managed.opened_at).total_seconds() / 60.0)
        if (
            age_minutes >= profile.time_stop_minutes
            and plan.current_r < 0.35
            and not plan.exit_reason
        ):
            plan.exit_reason = "discovery_time_stop_low_follow_through"
        return plan

    def should_pyramid(self, managed, quote, bars) -> bool:
        if not super().should_pyramid(managed, quote, bars):
            return False
        profile = self._profile(
            managed.setup_type,
            self.discovery_strategy_stats.get(managed.setup_type) or EdgeStats(),
        )
        return (
            profile.state == "champion"
            and profile.expectancy_r >= 0.08
            and profile.profit_factor >= 1.25
        )

    def status(self, account: Any | None = None) -> dict[str, Any]:
        payload = super().status(account)
        setups = [
            self._profile(key, stats)
            for key, stats in self.discovery_setup_stats.items()
            if stats.sample_size
        ]
        strategies = [
            self._profile(key, stats)
            for key, stats in self.discovery_strategy_stats.items()
            if stats.sample_size
        ]
        payload["discovery"] = {
            "model_version": self.MODEL_VERSION,
            "setup_profiles": len(setups),
            "strategy_profiles": len(strategies),
            "champions": sum(profile.state == "champion" for profile in setups),
            "challengers": sum(profile.state == "challenger" for profile in setups),
            "disabled": sum(profile.state == "disabled" for profile in setups),
            "top_setups": [
                profile.to_dict()
                for profile in sorted(setups, key=lambda item: item.rank_score, reverse=True)[:12]
            ],
            "top_strategies": [
                profile.to_dict()
                for profile in sorted(strategies, key=lambda item: item.rank_score, reverse=True)[:10]
            ],
            "promotion_gate": self.promotion_gate(),
            "profit_policy": {
                "monthly_stretch_target_usd": self.settings.nancy_monthly_profit_objective_usd,
                "weekly_stretch_target_usd": self.settings.nancy_weekly_profit_objective_usd,
                "upside_cap_usd": None,
                "policy": (
                    "maximize qualified positive-edge profit; never force trades, raise hard risk, "
                    "or lower evidence standards to catch up"
                ),
            },
        }
        if account is not None:
            payload["discovery"]["profit_policy"]["monthly_progress_usd"] = round(
                float(getattr(account, "month_pnl", 0.0)), 2
            )
        return payload


class DiscoveryAlphaMarketScanner(CalibratedAlphaMarketScanner):
    """Champion/challenger gate layered on the calibrated V2 scanner."""

    MODEL_VERSION = "alpha-discovery-v3"

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.discovery_priorities: dict[str, float] = {}
        self.discovery_rejections: dict[str, int] = defaultdict(int)

    @property
    def discovery_alpha(self) -> DiscoveryAlphaBrain:
        assert isinstance(self.alpha, DiscoveryAlphaBrain)
        return self.alpha

    async def _ingest_historical_news(self, symbol: str) -> None:
        method = getattr(self.market_data, "get_news_events", None)
        if not callable(method):
            return
        try:
            events = await method(symbol)
        except Exception:  # noqa: BLE001 - missing catalyst history must not invent evidence
            return
        for event in events:
            self.alpha.ingest_news(
                event_id=str(event["id"]),
                symbols=event.get("symbols") or [symbol],
                headline=str(event.get("headline") or ""),
                summary=str(event.get("summary") or ""),
                source=str(event.get("source") or "historical"),
                timestamp=event["timestamp"],
                url=event.get("url"),
            )

    async def _analyze_symbol(self, symbol: str, risk_meter: int, quote=None):
        await self._ingest_historical_news(symbol)
        return await super()._analyze_symbol(symbol, risk_meter, quote=quote)

    async def _settle_shadow_observations(self) -> None:
        if not self._shadow_pending or not isinstance(self.alpha, DiscoveryAlphaBrain):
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
        bars_cache: dict[str, list[Bar]] = {}
        for observation in matured:
            try:
                bars = bars_cache.get(observation.symbol)
                if bars is None:
                    limit = int(max(45, self.settings.nancy_alpha_shadow_horizon_minutes + 10))
                    bars = await self.market_data.get_bars(observation.symbol, limit=limit)
                    bars_cache[observation.symbol] = bars
                window = [
                    bar
                    for bar in bars
                    if observation.observed_at <= bar.timestamp <= observation.due_at
                ]
                final_price = window[-1].close if window else 0.0
                if final_price <= 0:
                    quote = await self.market_data.get_quote(observation.symbol)
                    if quote.timestamp < observation.due_at:
                        if now - observation.due_at > max_age:
                            self._shadow_pending.pop(observation.observation_id, None)
                            self.shadow_dropped += 1
                        continue
                    final_price = quote.last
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
                    direction * (final_price - observation.entry_price) / risk_dollars
                    - observation.transaction_cost_r
                )
                if window:
                    if bearish:
                        favorable_price = min(bar.low for bar in window)
                        adverse_price = max(bar.high for bar in window)
                    else:
                        favorable_price = max(bar.high for bar in window)
                        adverse_price = min(bar.low for bar in window)
                    mfe_r = max(
                        0.0,
                        direction * (favorable_price - observation.entry_price) / risk_dollars
                        - observation.transaction_cost_r,
                    )
                    mae_r = min(
                        0.0,
                        direction * (adverse_price - observation.entry_price) / risk_dollars
                        - observation.transaction_cost_r,
                    )
                else:
                    mfe_r = max(0.0, raw_r)
                    mae_r = min(0.0, raw_r)

                self.alpha.record_shadow_outcome_extended(
                    observation_id=observation.observation_id,
                    fingerprint=observation.fingerprint,
                    strategy=observation.strategy,
                    outcome_r=raw_r,
                    mfe_r=mfe_r,
                    mae_r=mae_r,
                )
                self._shadow_pending.pop(observation.observation_id, None)
                self.shadow_settled += 1
            except Exception:  # noqa: BLE001 - shadow evidence must never block trading
                if now - observation.due_at > max_age:
                    self._shadow_pending.pop(observation.observation_id, None)
                    self.shadow_dropped += 1

    def _discovery_reject(self, opportunity: CompositeOpportunity, reason: str) -> bool:
        self.discovery_rejections[reason] += 1
        assessment = self.alpha.last_assessments.get(opportunity.symbol)
        if assessment is not None:
            assessment.allowed = False
            assessment.reason = reason
        self.alpha.entries_blocked_by_alpha += 1
        return False

    def _profit_quality_pass(self, opportunity: CompositeOpportunity) -> bool:
        if not super()._profit_quality_pass(opportunity):
            return False
        assessment = self.alpha.last_assessments.get(opportunity.symbol)
        if assessment is None:
            assessment = self.alpha.apply_assessment(opportunity)
        profile = self.discovery_alpha.profile_for(
            assessment.fingerprint,
            opportunity.strategy,
        )
        win_probability, expected_r = self.discovery_alpha.rank_assessment(
            opportunity,
            assessment,
            profile,
        )
        assessment.win_probability = win_probability
        assessment.expected_value_r = expected_r

        if profile.state == "disabled":
            return self._discovery_reject(
                opportunity,
                "Alpha Discovery disabled statistically negative setup family",
            )

        # -----------------------------------------------------
        # Executed-evidence bootstrap lane
        # -----------------------------------------------------
        # This lane cannot bypass calibration, because this method
        # runs only after the parent Alpha calibration gate passes.
        #
        # It also cannot bypass a DISABLED profile above.
        # Its sole purpose is to prevent WATCH setups from being
        # permanently unable to collect the executed samples required
        # to become challengers.
        bootstrap_eligible = False

        if (
            profile.state == "watch"
            and bool(
                getattr(
                    self.settings,
                    "nancy_alpha_discovery_bootstrap_enabled",
                    True,
                )
            )
        ):
            bootstrap_max_executed = int(
                getattr(
                    self.settings,
                    "nancy_alpha_discovery_bootstrap_max_executed_samples",
                    3,
                )
            )
            setup_executed_samples = (
                self.discovery_alpha.executed_samples_for_fingerprint(
                    assessment.fingerprint
                )
            )

            bootstrap_eligible = bool(
                setup_executed_samples < bootstrap_max_executed
                and opportunity.score
                >= int(
                    getattr(
                        self.settings,
                        "nancy_alpha_discovery_bootstrap_min_score",
                        92,
                    )
                )
                and opportunity.independent_confirmation_count
                >= int(
                    getattr(
                        self.settings,
                        "nancy_alpha_discovery_bootstrap_min_confirmations",
                        3,
                    )
                )
                and win_probability
                >= float(
                    getattr(
                        self.settings,
                        "nancy_alpha_discovery_bootstrap_min_win_probability",
                        0.455,
                    )
                )
                and expected_r
                >= float(
                    getattr(
                        self.settings,
                        "nancy_alpha_discovery_bootstrap_min_expected_value_r",
                        0.10,
                    )
                )
                and opportunity.risk_meter
                <= int(
                    getattr(
                        self.settings,
                        "nancy_alpha_discovery_bootstrap_max_risk_meter",
                        25,
                    )
                )
            )

        if profile.state == "champion":
            min_p, min_ev = 0.455, 0.10
        elif profile.state == "challenger":
            min_p, min_ev = 0.47, 0.13
        else:
            min_p, min_ev = 0.50, 0.18
            if (
                (
                    opportunity.score < 90
                    or opportunity.independent_confirmation_count < 3
                )
                and not bootstrap_eligible
            ):
                return self._discovery_reject(
                    opportunity,
                    "Alpha Discovery watch setup reserved for high-evidence exploration",
                )

        if win_probability < min_p and not bootstrap_eligible:
            return self._discovery_reject(
                opportunity,
                f"Alpha Discovery {profile.state} probability below promotion threshold",
            )
        if expected_r < min_ev and not bootstrap_eligible:
            return self._discovery_reject(
                opportunity,
                f"Alpha Discovery {profile.state} after-cost EV below promotion threshold",
            )

        fraction = self.discovery_alpha.position_fraction(
            opportunity,
            profile,
            win_probability,
            expected_r,
        )
        if bootstrap_eligible:
            fraction = min(
                fraction,
                float(
                    getattr(
                        self.settings,
                        "nancy_alpha_discovery_bootstrap_position_fraction",
                        0.08,
                    )
                ),
            )

            # Bootstrap trades never receive High-Conviction authority.
            opportunity.high_conviction_candidate = False
            opportunity.high_conviction_eligible = False

            opportunity.approval_reasons.append(
                "cold_start_exploration: calibration passed; "
                f"executed_samples={setup_executed_samples}; "
                f"bootstrap size cap={fraction:.0%}"
            )

        opportunity.proposed_position_size = fraction
        opportunity.approval_reasons.append(
            f"Alpha Discovery {profile.state}: size cap {fraction:.0%}, "
            f"EV {expected_r:+.2f}R, p={win_probability:.1%}"
        )

        min_challenger = int(
            self.discovery_alpha._cfg(
                self.settings,
                "nancy_alpha_discovery_challenger_samples",
                15,
            )
        )
        min_executed = int(
            self.discovery_alpha._cfg(
                self.settings,
                "nancy_alpha_discovery_challenger_min_executed_samples",
                3,
            )
        )
        if (
            profile.sample_size >= min_challenger
            and profile.executed_samples >= min_executed
        ):
            entry = float(assessment.entry_price)
            original_risk = max(entry - float(assessment.stop_price), entry * 0.005)
            learned_stop = entry - original_risk * profile.stop_fraction_r
            assessment.stop_price = round(max(float(assessment.stop_price), learned_stop), 2)
            risk = max(entry - assessment.stop_price, 0.01)
            assessment.partial_target_price = round(entry + risk * profile.partial_r, 2)
            assessment.runner_target_price = round(entry + risk * profile.runner_r, 2)
            opportunity.stop = assessment.stop_price
            opportunity.targets = [
                assessment.partial_target_price,
                assessment.runner_target_price,
            ]

        state_bonus = {"champion": 300.0, "challenger": 180.0, "watch": 60.0}[profile.state]
        self.discovery_priorities[opportunity.symbol] = (
            state_bonus + profile.rank_score + expected_r * 100.0 + opportunity.score
        )
        assessment.allowed = True

        if bootstrap_eligible:
            assessment.reason = (
                "Alpha Discovery cold_start_exploration passed calibration "
                "with reduced-risk executed-evidence authority"
            )
        else:
            assessment.reason = (
                f"Alpha Discovery {profile.state} passed after-cost probability, "
                "exit, and sizing intelligence"
            )

        self.alpha.last_assessments[opportunity.symbol] = assessment
        return True

    async def scan_snapshot(self, *args, **kwargs):
        snapshot = await super().scan_snapshot(*args, **kwargs)
        snapshot.opportunities.sort(
            key=lambda item: (
                self.discovery_priorities.get(item.symbol, 0.0),
                item.score,
            ),
            reverse=True,
        )
        self.latest_snapshot = snapshot
        return snapshot

    async def scan_symbol(self, *args, **kwargs):
        opportunities = await super().scan_symbol(*args, **kwargs)
        return sorted(
            opportunities,
            key=lambda item: (
                self.discovery_priorities.get(item.symbol, 0.0),
                item.score,
            ),
            reverse=True,
        )

    def calibration_status(self) -> dict[str, object]:
        payload = super().calibration_status()
        payload["model_version"] = self.MODEL_VERSION
        payload["discovery_rejections"] = dict(self.discovery_rejections)
        payload["promotion_gate"] = self.discovery_alpha.promotion_gate()
        return payload


class DiscoveryRiskManager(RiskManager):
    """Use Alpha's edge-based size as a cap; never expands existing hard limits."""

    def approve_trade(
        self,
        account: AccountSnapshot,
        positions,
        opportunity,
        stop_distance_pct: float,
        trades_today: int = 0,
        system_blockers: list[str] | None = None,
    ) -> TradeApproval:
        approval = super().approve_trade(
            account,
            positions,
            opportunity,
            stop_distance_pct,
            trades_today,
            system_blockers,
        )
        if not approval.approved:
            return approval
        requested_fraction = float(getattr(opportunity, "proposed_position_size", 0.0) or 0.0)
        if requested_fraction <= 0:
            return approval
        existing_hard_cap = (
            self.settings.nancy_max_high_conviction_exposure_pct
            if opportunity.high_conviction_candidate
            else self.settings.nancy_max_position_concentration_pct
        )
        fraction = max(0.01, min(requested_fraction, existing_hard_cap))
        edge_cap = account.equity * fraction
        if approval.max_position_value > edge_cap:
            approval.max_position_value = round(edge_cap, 2)
            approval.planned_risk = round(
                min(approval.planned_risk, edge_cap * max(stop_distance_pct, 0.0)),
                2,
            )
        approval.approval_reasons.append(
            f"Alpha Discovery edge-size cap {fraction:.0%} respected within hard risk limits"
        )
        return approval


class DiscoveryBootstrapEntryMixin:
    """Enforce bootstrap limits on actual entries, not scanner observations."""

    @staticmethod
    def _is_bootstrap_opportunity(opportunity: CompositeOpportunity) -> bool:
        return any(
            str(reason).startswith("cold_start_exploration:")
            for reason in opportunity.approval_reasons
        )

    def _bootstrap_entry_day(self):
        simulated_clock = getattr(self.status, "simulated_clock", None)
        return (simulated_clock or utc_now()).astimezone(EASTERN).date()

    async def _consider_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:
        # Event-driven scans and the session loop may submit concurrently.
        if not hasattr(self, "_bootstrap_entry_lock"):
            self._bootstrap_entry_lock = asyncio.Lock()
        async with self._bootstrap_entry_lock:
            return await self._consider_bootstrap_entry(opportunity)

    async def _consider_bootstrap_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:
        bootstrap = self._is_bootstrap_opportunity(opportunity)
        if bootstrap:
            day = self._bootstrap_entry_day()
            if getattr(self, "_bootstrap_trade_day", None) != day:
                self._bootstrap_trade_day = day
                self._bootstrap_trades_today = 0
            max_daily = max(
                0,
                int(
                    getattr(
                        self.settings,
                        "nancy_alpha_discovery_bootstrap_max_trades_per_day",
                        1,
                    )
                ),
            )
            if int(getattr(self, "_bootstrap_trades_today", 0)) >= max_daily:
                reason = "Alpha Discovery bootstrap daily executed-trade cap reached"
                await self._journal_rejection(opportunity, [reason])
                return {
                    "action": "rejected",
                    "symbol": opportunity.symbol,
                    "reasons": [reason],
                }

        result = await super()._consider_entry(opportunity)
        if bootstrap and result.get("action") == "entered":
            self._bootstrap_trades_today = int(
                getattr(self, "_bootstrap_trades_today", 0)
            ) + 1
        return result


class DiscoveryAlphaPaperTrader(DiscoveryBootstrapEntryMixin, AlphaPaperTrader):
    """Semantic V3 trader; hard execution and portfolio risk remain inherited."""


class DiscoveryHistoricalReplayProvider(HistoricalReplayProvider):
    """Replay provider with a broader liquid universe and past-only historical Alpaca news."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._discovery_loaded = False
        self._news_by_symbol: dict[str, list[dict[str, Any]]] = defaultdict(list)

    async def list_tradable_symbols(self) -> list[str]:
        return list(DISCOVERY_SYMBOLS)

    async def initialize(self) -> None:
        await super().initialize()
        if self._discovery_loaded:
            return
        if self.using_real_historical_bars:
            await self._load_extra_bars()
            await self._load_historical_news()
        self._discovery_loaded = True

    async def _load_extra_bars(self) -> None:
        extras = [symbol for symbol in DISCOVERY_SYMBOLS if symbol not in self._bars_by_symbol]
        if not extras:
            return
        bounds = self.session_bounds()
        if not bounds or not self.settings.is_paper_configured:
            return
        open_utc, close_utc = bounds
        headers = {
            "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value(),
        }
        for symbol in extras:
            self._bars_by_symbol[symbol] = []
        params: dict[str, str | int] = {
            "symbols": ",".join(extras),
            "timeframe": "1Min",
            "start": open_utc.isoformat(),
            "end": close_utc.isoformat(),
            "limit": 10_000,
            "feed": self.settings.nancy_replay_alpaca_feed,
            "adjustment": "all",
            "sort": "asc",
        }
        page_token = None
        try:
            async with httpx.AsyncClient(
                base_url=self.settings.alpaca_market_data_base_url,
                timeout=30,
                transport=self._transport,
            ) as client:
                while True:
                    request_params = dict(params)
                    if page_token:
                        request_params["page_token"] = page_token
                    response = await client.get(
                        "/v2/stocks/bars",
                        params=request_params,
                        headers=headers,
                    )
                    response.raise_for_status()
                    payload = response.json()
                    for symbol, items in (payload.get("bars") or {}).items():
                        if symbol not in self._bars_by_symbol:
                            continue
                        for item in items:
                            timestamp = self._as_utc(datetime.fromisoformat(str(item["t"])))
                            if open_utc <= timestamp < close_utc:
                                self._bars_by_symbol[symbol].append(
                                    Bar(
                                        symbol=symbol,
                                        timestamp=timestamp,
                                        open=float(item["o"]),
                                        high=float(item["h"]),
                                        low=float(item["l"]),
                                        close=float(item["c"]),
                                        volume=int(item["v"]),
                                    )
                                )
                    page_token = payload.get("next_page_token")
                    if not page_token:
                        break
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            self.limitations.append(
                "Alpha Discovery could not load the expanded replay universe for this session."
            )
        for symbol in extras:
            self._bars_by_symbol[symbol].sort(key=lambda bar: bar.timestamp)

    async def _load_historical_news(self) -> None:
        bounds = self.session_bounds()
        if not bounds or not self.settings.is_paper_configured:
            return
        open_utc, close_utc = bounds
        headers = {
            "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value(),
        }
        params: dict[str, str | int] = {
            "symbols": ",".join(DISCOVERY_SYMBOLS),
            "start": (open_utc - timedelta(hours=16)).isoformat(),
            "end": close_utc.isoformat(),
            "sort": "asc",
            "limit": 50,
        }
        page_token = None
        pages = 0
        loaded = 0
        try:
            async with httpx.AsyncClient(
                base_url=self.settings.alpaca_market_data_base_url,
                timeout=20,
                transport=self._transport,
            ) as client:
                while pages < 12:
                    request_params = dict(params)
                    if page_token:
                        request_params["page_token"] = page_token
                    response = await client.get(
                        "/v1beta1/news",
                        params=request_params,
                        headers=headers,
                    )
                    response.raise_for_status()
                    payload = response.json()
                    for item in payload.get("news") or []:
                        timestamp = self._as_utc(
                            datetime.fromisoformat(str(item["created_at"]))
                        )
                        event = {
                            "id": f"historical:{item.get('id')}:{timestamp.isoformat()}",
                            "symbols": [str(value).upper() for value in item.get("symbols") or []],
                            "headline": item.get("headline") or "",
                            "summary": item.get("summary") or "",
                            "source": item.get("source") or "alpaca_historical_news",
                            "timestamp": timestamp,
                            "url": item.get("url"),
                        }
                        for symbol in event["symbols"]:
                            if symbol in DISCOVERY_SYMBOLS:
                                self._news_by_symbol[symbol].append(event)
                                loaded += 1
                    page_token = payload.get("next_page_token")
                    pages += 1
                    if not page_token:
                        break
            if loaded:
                self.limitations.append(
                    "Past-only Alpaca historical news is loaded for Alpha Discovery; "
                    "future article timestamps remain hidden until simulated time reaches them."
                )
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            self.limitations.append(
                "Historical news was unavailable for this replay session; no synthetic catalyst was substituted."
            )

    async def get_news_events(self, symbol: str) -> list[dict[str, Any]]:
        await self.initialize()
        now = self.current_time()
        return [
            event
            for event in self._news_by_symbol.get(symbol, [])
            if event["timestamp"] <= now
        ]


def build_discovery_alpha_scanner(
    market_data: MarketDataProvider,
    settings: Settings,
    alpha: DiscoveryAlphaBrain,
) -> DiscoveryAlphaMarketScanner:
    scanner = build_alpha_scanner(market_data, settings, alpha)
    return DiscoveryAlphaMarketScanner(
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


class DiscoveryAlphaReplayTrader(DiscoveryBootstrapEntryMixin, CalibratedAlphaReplayTrader):
    """Replay trader using V3 discovery, broader symbols, historical news and smart sizing."""

    def _configure_engines(
        self,
        config: ReplayPracticeConfig,
        starting_clock=None,
    ) -> None:
        self.market_data = DiscoveryHistoricalReplayProvider(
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
        self.scanner = DiscoveryAlphaMarketScanner(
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
        self.risk = DiscoveryRiskManager(self.settings)
        self.positions = {}
        self.journal_cache = {}


class SequentialDiscoveryAlphaReplayTrader(DiscoveryAlphaReplayTrader):
    """Keep only past-session knowledge during chronological walk-forward research."""

    async def start(self, config: ReplayPracticeConfig):
        return await ReplayPracticeTrader.start(self, config)


def install_dynamic_universe(provider: AlpacaBasicProvider, settings: Settings) -> None:
    """Promote liquid/active movers into the 30-symbol stream/scan universe.

    The current Alpaca Basic equity WebSocket entitlement is 30 symbols. Screener access
    is best-effort: if it is unavailable for the account/feed, Nancy fails back to the
    curated liquid universe instead of substituting unknown data.
    """

    provider._discovery_symbols = [
        "SPY",
        "QQQ",
        *[symbol for symbol in DISCOVERY_SYMBOLS if symbol not in {"SPY", "QQQ"}],
    ]
    provider._discovery_symbols_at = None

    async def list_discovery_symbols(self) -> list[str]:
        now = datetime.now(tz=UTC)
        refreshed = getattr(self, "_discovery_symbols_at", None)
        if refreshed and (now - refreshed).total_seconds() < 60:
            return list(self._discovery_symbols)
        headers = self._headers()
        if not headers:
            return list(self._discovery_symbols)
        candidates: list[str] = []
        try:
            async with httpx.AsyncClient(
                base_url=settings.alpaca_market_data_base_url,
                timeout=8,
            ) as client:
                active_response, mover_response = await asyncio.gather(
                    client.get(
                        "/v1beta1/screener/stocks/most-actives",
                        params={"by": "volume", "top": 40},
                        headers=headers,
                    ),
                    client.get(
                        "/v1beta1/screener/stocks/movers",
                        params={"top": 20},
                        headers=headers,
                    ),
                )
            if active_response.status_code < 400:
                for item in active_response.json().get("most_actives") or []:
                    candidates.append(str(item.get("symbol") or "").upper())
            if mover_response.status_code < 400:
                mover_payload = mover_response.json()
                for bucket in ("gainers", "losers"):
                    for item in mover_payload.get(bucket) or []:
                        candidates.append(str(item.get("symbol") or "").upper())
        except (httpx.HTTPError, ValueError, TypeError):
            candidates = []

        ordered: list[str] = []
        # Benchmarks remain present for relative-strength intelligence.
        for symbol in ["SPY", "QQQ", *candidates, *DISCOVERY_SYMBOLS]:
            if symbol and symbol not in ordered:
                ordered.append(symbol)
        limit = min(30, max(10, int(settings.nancy_realtime_symbol_limit)))
        self._discovery_symbols = ordered[:limit]
        self._discovery_symbols_at = now
        return list(self._discovery_symbols)

    provider.list_tradable_symbols = MethodType(list_discovery_symbols, provider)
