from __future__ import annotations

from app.adapters.market_data.base import MarketDataProvider
from app.config import Settings
from app.domain.chart import ChartIntelligenceEngine
from app.domain.composite import CompositeOpportunityEngine
from app.domain.enums import InformationStatus
from app.domain.provenance import InformationProvenanceEngine
from app.domain.schemas import (
    AccountSnapshot,
    CompositeOpportunity,
    InformationProvenance,
    Opportunity,
    Position,
    Quote,
)
from app.domain.scoring import OpportunityScorer
from app.domain.strategies import StrategyContext, StrategyRegistry
from app.domain.trend import TrendIntelligenceEngine
from app.services.alpha_brain import AlphaIntelligenceBrain
from app.services.market_clock import MarketClock
from app.services.scanner import MarketScanner

CATALYST_STRATEGIES = {
    "earnings-momentum",
    "catalyst-momentum",
    "news-momentum",
}


class AlphaMarketScanner(MarketScanner):
    """MarketScanner with EV gating, setup learning, and verified catalyst enrichment."""

    def __init__(self, *args, alpha: AlphaIntelligenceBrain, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.alpha = alpha

    def _profit_quality_pass(self, opportunity: CompositeOpportunity) -> bool:
        if not super()._profit_quality_pass(opportunity):
            return False
        if not bool(getattr(self.settings, "nancy_alpha_brain_enabled", True)):
            return True

        # The composite/risk path owns the initial stop. Alpha may protect profits after
        # entry, but it does not shrink a newly approved stop before the thesis is proven.
        baseline_stop = opportunity.stop
        assessment = self.alpha.apply_assessment(opportunity)
        if baseline_stop and opportunity.proposed_entry:
            entry = float(opportunity.proposed_entry)
            baseline_risk = abs(entry - baseline_stop)
            if entry > 0 and baseline_risk > 0:
                risk_pct = baseline_risk / entry
                assessment.stop_price = round(baseline_stop, 2)
                assessment.stop_distance_pct = round(risk_pct, 5)
                assessment.partial_target_price = round(
                    entry
                    + baseline_risk
                    * float(getattr(self.settings, "nancy_alpha_partial_profit_r", 1.5)),
                    2,
                )
                assessment.runner_target_price = round(
                    entry
                    + baseline_risk
                    * float(getattr(self.settings, "nancy_alpha_runner_target_r", 3.0)),
                    2,
                )
                assessment.transaction_cost_r = round(
                    (
                        opportunity.quote.spread_pct
                        + self.settings.nancy_paper_slippage_bps / 10_000
                    )
                    / risk_pct,
                    4,
                )
                assessment.expected_value_r = round(
                    assessment.win_probability * 1.9
                    - (1 - assessment.win_probability)
                    - assessment.transaction_cost_r,
                    4,
                )
                opportunity.stop = assessment.stop_price
                opportunity.targets = [
                    assessment.partial_target_price,
                    assessment.runner_target_price,
                ]
                opportunity.expected_slippage = assessment.transaction_cost_r

        # Past-only strategy circuit breaker. It needs a meaningful sample and weak
        # expectancy plus weak profit factor; one bad trade cannot disable a strategy.
        strategy_stats = self.alpha.strategy_stats.get(opportunity.strategy)
        strategy_suppressed = bool(
            strategy_stats
            and strategy_stats.sample_size >= 20
            and strategy_stats.expectancy_r < -0.05
            and strategy_stats.profit_factor < 0.90
        )

        feature = self.alpha.features.get(opportunity.symbol, {})
        catalyst = self.alpha.catalyst_context(
            opportunity.symbol,
            opportunity.direction,
            opportunity.quote.timestamp,
        )
        tokens = {part.strip() for part in opportunity.strategy.split(",") if part.strip()}
        has_structure = "vwap" in tokens or "breakout" in tokens
        has_verified_catalyst = catalyst["aligned_score"] >= 55

        # Momentum needs an observable market structure or a real catalyst. Trend and
        # relative strength alone are context, not an entry trigger; this avoids buying
        # stretched/noisy continuation just because several correlated signals agree.
        unstructured_momentum = (
            "momentum" in tokens
            and not has_structure
            and not has_verified_catalyst
        )

        # Intraday low-energy guard uses only bars visible at decision time. It applies
        # to unstructured momentum/trend combinations, not VWAP/breakout or real catalyst
        # setups, so Nancy avoids manufacturing momentum from quiet tape.
        low_energy = (
            float(feature.get("atr_pct") or 0.0) <= 0.0025
            and float(feature.get("volume_accel") or 1.0) < 1.10
            and not has_verified_catalyst
        )
        low_energy_block = low_energy and not has_structure

        assessment.allowed = bool(
            assessment.allowed
            and assessment.expected_value_r
            >= float(getattr(self.settings, "nancy_alpha_min_expected_value_r", 0.08))
            and not strategy_suppressed
            and not unstructured_momentum
            and not low_energy_block
        )
        if strategy_suppressed:
            assessment.reason = "learned negative strategy combination"
        elif unstructured_momentum:
            assessment.reason = (
                "momentum requires VWAP, breakout structure, or verified public catalyst"
            )
        elif low_energy_block:
            assessment.reason = "low-energy tape without structure or verified catalyst"
        elif assessment.allowed:
            assessment.reason = "positive expected value after baseline-risk calibration"

        self.alpha.last_assessments[opportunity.symbol] = assessment
        return assessment.allowed

    async def scan_symbol(
        self,
        account: AccountSnapshot,
        positions: list[Position],
        risk_meter: int,
        symbol: str,
    ) -> list[CompositeOpportunity]:
        del account, positions
        raw = await self._analyze_symbol(symbol, risk_meter)
        composites, _ = self.composite_engine.aggregate(raw)
        qualified = [item for item in composites if self._profit_quality_pass(item)]
        return sorted(qualified, key=lambda item: item.score, reverse=True)

    async def _analyze_symbol(
        self,
        symbol: str,
        risk_meter: int,
        quote: Quote | None = None,
    ) -> list[Opportunity]:
        quote = quote or await self.market_data.get_quote(symbol)
        if quote.last <= 3 or quote.spread_pct > 0.03 or quote.volume < 100_000:
            return []

        bars = await self.market_data.get_bars(symbol, limit=60)
        bars_by_timeframe = {
            "1m": bars[-30:],
            "5m": bars[-45::5] or bars,
            "15m": bars[-60::15] or bars,
            "1h": bars[-60::30] or bars,
            "daily": bars,
            "weekly": bars,
        }
        trend = self.trend_engine.score(symbol, bars_by_timeframe)
        chart = self.chart_engine.analyze(symbol, bars)
        self.alpha.observe_market(symbol, quote, bars, trend, chart)
        context = StrategyContext(quote=quote, bars=bars, trend=trend, chart=chart)
        signals = self.strategies.generate_signals(context)

        catalyst_threshold = int(
            getattr(self.settings, "nancy_alpha_min_directional_catalyst_score", 55)
        )
        verified_signals = []
        for signal in signals:
            catalyst = self.alpha.catalyst_context(symbol, signal.direction, quote.timestamp)
            signal.metadata["catalyst_context"] = catalyst
            signal.metadata["catalyst_adverse"] = (
                catalyst["adverse_score"] >= catalyst_threshold
            )
            aligned = catalyst["aligned_score"] >= catalyst_threshold
            if signal.strategy in CATALYST_STRATEGIES and not aligned:
                # A strategy named earnings/news/catalyst must have a real, timestamped,
                # verified public catalyst. Trend+volume alone is not a catalyst.
                continue
            if aligned:
                signal.metadata["catalyst_verified"] = True
                signal.metadata["catalyst_score"] = catalyst["aligned_score"]
                signal.metadata["catalyst_headlines"] = catalyst["summaries"]
            verified_signals.append(signal)

        provenance = InformationProvenance(
            source="market_data:alpaca_or_demo+public_catalyst_brain",
            public_status=InformationStatus.PUBLIC,
            verification_status="verified_public_market_data",
            reliability=0.70,
        )
        return [
            self.scorer.score(
                signal,
                trend,
                chart,
                quote,
                provenance,
                risk_meter,
                bar_data_timestamp=bars[-1].timestamp if bars else quote.timestamp,
            )
            for signal in verified_signals
        ]


def build_alpha_scanner(
    market_data: MarketDataProvider,
    settings: Settings,
    alpha: AlphaIntelligenceBrain,
) -> AlphaMarketScanner:
    provenance_engine = InformationProvenanceEngine()
    return AlphaMarketScanner(
        market_data=market_data,
        strategies=StrategyRegistry(),
        trend_engine=TrendIntelligenceEngine(),
        chart_engine=ChartIntelligenceEngine(),
        scorer=OpportunityScorer(provenance_engine),
        composite_engine=CompositeOpportunityEngine(
            freshness_thresholds=settings.freshness_thresholds_seconds,
            family_caps=settings.signal_family_caps,
        ),
        market_clock=MarketClock(settings),
        max_concurrency=settings.nancy_parallel_scan_workers,
        symbol_timeout_seconds=settings.nancy_symbol_analysis_timeout_seconds,
        settings=settings,
        alpha=alpha,
    )
