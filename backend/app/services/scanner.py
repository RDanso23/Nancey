from app.adapters.market_data.base import MarketDataProvider
from app.config import Settings
from app.domain.bar_utils import resample_bars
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
    ScannerSnapshot,
)
from app.domain.scoring import OpportunityScorer
from app.domain.strategies import StrategyContext, StrategyRegistry
from app.domain.trend import TrendIntelligenceEngine
from app.services.market_clock import MarketClock


def _apply_real_minute_volume_context(quote, bars):
    if len(bars) < 2:
        return
    previous = bars[-21:-1]
    if not previous:
        return
    average = sum(bar.volume for bar in previous) / len(previous)
    if average <= 0:
        return
    quote.volume = max(1, int(bars[-1].volume))
    quote.avg_volume = max(1, int(average))


def _intraday_frames(bars):
    frames = {
        "1m": bars[-30:],
        "5m": resample_bars(bars, 5)[-18:],
        "15m": resample_bars(bars, 15)[-12:],
        "1h": resample_bars(bars, 60)[-6:],
    }
    return {name: frame for name, frame in frames.items() if len(frame) >= 3}


DATA_DEPENDENT_STRATEGIES_WITHOUT_ADAPTER = {
    "earnings-momentum",
    "catalyst-momentum",
    "news-momentum",
    "bullish-options-momentum",
    "bearish-options-momentum",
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
        raw_opportunities, symbols_scanned = await self.scan_raw(
            account, positions, risk_meter, limit
        )
        composites, metrics = self.composite_engine.aggregate(raw_opportunities)
        metrics.symbols_scanned = symbols_scanned
        metrics.qualified_symbols = len(composites)
        metrics.raw_strategy_signals = len(raw_opportunities)
        market_session = (
            self.market_clock.status()
            if self.market_clock
            else ScannerSnapshot().market_session
        )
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
        symbols = (await self.market_data.list_tradable_symbols())[:limit]
        benchmark_bars = await self.market_data.get_bars(
            "SPY", timeframe="1Min", limit=180
        )
        benchmark_frames = (
            _intraday_frames(benchmark_bars) if len(benchmark_bars) >= 3 else {}
        )
        opportunities: list[Opportunity] = []
        symbols_scanned = 0
        for symbol in symbols:
            symbols_scanned += 1
            quote = await self.market_data.get_quote(symbol)
            if quote.last <= 3 or quote.spread_pct > 0.03 or quote.volume < 100_000:
                continue
            bars = await self.market_data.get_bars(
                symbol, timeframe="1Min", limit=180
            )
            if len(bars) < 3:
                continue
            _apply_real_minute_volume_context(quote, bars)
            bars_by_timeframe = _intraday_frames(bars)
            trend = self.trend_engine.score(
                symbol,
                bars_by_timeframe,
                None if symbol == "SPY" else benchmark_frames,
            )
            chart = self.chart_engine.analyze(symbol, bars[-60:])
            context = StrategyContext(
                quote=quote,
                bars=bars,
                trend=trend,
                chart=chart,
            )
            signals = [
                signal
                for signal in self.strategies.generate_signals(context)
                if signal.strategy not in DATA_DEPENDENT_STRATEGIES_WITHOUT_ADAPTER
            ]
            provenance = InformationProvenance(
                source=getattr(
                    self.market_data,
                    "data_source_label",
                    getattr(
                        self.market_data,
                        "historical_data_source",
                        "market_data:unknown",
                    ),
                ),
                public_status=InformationStatus.PUBLIC,
                verification_status="verified_public_market_data",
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
        return sorted(
            opportunities, key=lambda item: item.score, reverse=True
        ), symbols_scanned


def build_default_scanner(
    market_data: MarketDataProvider, settings: Settings | None = None
) -> MarketScanner:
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
