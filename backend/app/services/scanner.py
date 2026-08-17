from app.adapters.market_data.base import MarketDataProvider
from app.config import Settings
from app.domain.chart import ChartIntelligenceEngine
from app.domain.composite import CompositeOpportunityEngine
from app.domain.enums import InformationStatus, SignalDirection
from app.domain.provenance import InformationProvenanceEngine
from app.domain.schemas import (
    AccountSnapshot,
    CompositeOpportunity,
    InformationProvenance,
    Opportunity,
    Position,
    ScannerSnapshot,
)
from app.domain.scoring import OpportunityScorer
from app.domain.strategies import StrategyContext, StrategyRegistry
from app.domain.trend import TrendIntelligenceEngine
from app.services.market_clock import MarketClock

OPTION_DIRECTIONS = {
    SignalDirection.LONG_CALL,
    SignalDirection.LONG_PUT,
    SignalDirection.DEBIT_CALL_SPREAD,
    SignalDirection.DEBIT_PUT_SPREAD,
}


class MarketScanner:
    def __init__(
        self,
        market_data: MarketDataProvider,
        strategies: StrategyRegistry,
        trend_engine: TrendIntelligenceEngine,
        chart_engine: ChartIntelligenceEngine,
        scorer: OpportunityScorer,
        composite_engine: CompositeOpportunityEngine,
        market_clock: MarketClock | None = None,
    ) -> None:
        self.market_data = market_data
        self.strategies = strategies
        self.trend_engine = trend_engine
        self.chart_engine = chart_engine
        self.scorer = scorer
        self.composite_engine = composite_engine
        self.market_clock = market_clock
        self.latest_snapshot = ScannerSnapshot()

    async def scan(
        self,
        account: AccountSnapshot,
        positions: list[Position],
        risk_meter: int,
        limit: int = 30,
    ) -> list[CompositeOpportunity]:
        snapshot = await self.scan_snapshot(account, positions, risk_meter, limit)
        return snapshot.opportunities

    async def scan_snapshot(
        self,
        account: AccountSnapshot,
        positions: list[Position],
        risk_meter: int,
        limit: int = 30,
    ) -> ScannerSnapshot:
        raw_opportunities, symbols_scanned = await self.scan_raw(account, positions, risk_meter, limit)
        composites, metrics = self.composite_engine.aggregate(raw_opportunities)
        metrics.symbols_scanned = symbols_scanned
        metrics.qualified_symbols = len(composites)
        metrics.raw_strategy_signals = len(raw_opportunities)
        market_session = self.market_clock.status() if self.market_clock else ScannerSnapshot().market_session
        snapshot = ScannerSnapshot(
            opportunities=composites,
            metrics=metrics,
            market_session=market_session,
        )
        self.latest_snapshot = snapshot
        return snapshot

    async def scan_raw(
        self,
        account: AccountSnapshot,
        positions: list[Position],
        risk_meter: int,
        limit: int = 30,
    ) -> tuple[list[Opportunity], int]:
        del account, positions
        capability = await self.market_data.capability()
        options_available = capability.real_time_options
        symbols = (await self.market_data.list_tradable_symbols())[:limit]
        opportunities: list[Opportunity] = []
        symbols_scanned = 0
        source = self._provenance_source()
        for symbol in symbols:
            symbols_scanned += 1
            quote = await self.market_data.get_quote(symbol)
            if quote.last <= 3 or quote.spread_pct > 0.03 or quote.volume < 100_000:
                continue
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
            context = StrategyContext(quote=quote, bars=bars, trend=trend, chart=chart)
            signals = [
                signal
                for signal in self.strategies.generate_signals(context)
                if options_available or signal.direction not in OPTION_DIRECTIONS
            ]
            provenance = InformationProvenance(
                source=source,
                public_status=InformationStatus.PUBLIC,
                verification_status=(
                    "synthetic_demo_market_data"
                    if "demo" in source
                    else "verified_public_market_data"
                ),
                reliability=0.65,
            )
            for signal in signals:
                opportunities.append(
                    self.scorer.score(
                        signal,
                        trend,
                        chart,
                        quote,
                        provenance,
                        risk_meter,
                        bar_data_timestamp=bars[-1].timestamp if bars else quote.timestamp,
                    )
                )
        return sorted(opportunities, key=lambda item: item.score, reverse=True), symbols_scanned

    def _provenance_source(self) -> str:
        historical_source = getattr(self.market_data, "historical_data_source", None)
        if historical_source:
            return f"market_data:{historical_source}"
        return str(getattr(self.market_data, "provenance_source", "market_data:unknown"))


def build_default_scanner(market_data: MarketDataProvider, settings: Settings | None = None) -> MarketScanner:
    settings = settings or Settings()
    provenance_engine = InformationProvenanceEngine()
    return MarketScanner(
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
    )
