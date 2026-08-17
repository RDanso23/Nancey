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
        assessment = self.alpha.apply_assessment(opportunity)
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
        for signal in signals:
            catalyst = self.alpha.catalyst_context(symbol, signal.direction, quote.timestamp)
            signal.metadata["catalyst_context"] = catalyst
            signal.metadata["catalyst_adverse"] = catalyst["adverse_score"] >= catalyst_threshold
            if catalyst["aligned_score"] >= catalyst_threshold:
                signal.metadata["catalyst_verified"] = True
                signal.metadata["catalyst_score"] = catalyst["aligned_score"]
                signal.metadata["catalyst_headlines"] = catalyst["summaries"]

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
            for signal in signals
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
