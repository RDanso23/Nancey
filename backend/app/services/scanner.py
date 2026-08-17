import asyncio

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
    ScannerSnapshot,
)
from app.domain.scoring import OpportunityScorer
from app.domain.strategies import StrategyContext, StrategyRegistry
from app.domain.trend import TrendIntelligenceEngine
from app.services.market_clock import MarketClock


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
        max_concurrency: int = 8,
        symbol_timeout_seconds: float = 6.0,
    ) -> None:
        self.market_data = market_data
        self.strategies = strategies
        self.trend_engine = trend_engine
        self.chart_engine = chart_engine
        self.scorer = scorer
        self.composite_engine = composite_engine
        self.market_clock = market_clock
        self.max_concurrency = max(1, max_concurrency)
        self.symbol_timeout_seconds = max(0.1, symbol_timeout_seconds)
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
        symbols = (await self.market_data.list_tradable_symbols())[:limit]
        if not symbols:
            return [], 0

        # Alpaca supports a multi-symbol latest-quotes endpoint. When the provider exposes it,
        # take one common quote snapshot first and let independent workers fetch/analyze bars.
        # This preserves concurrent brains while avoiding one extra REST call per symbol.
        preloaded_quotes = await self._bulk_quotes_if_available(symbols)

        # Each symbol gets an independent analysis task. The semaphore bounds simultaneous
        # market-data work so Nancy can react to co-occurring moves without flooding the feed.
        semaphore = asyncio.Semaphore(self.max_concurrency)
        per_symbol: list[list[Opportunity] | None] = [None] * len(symbols)

        async def analyze(index: int, symbol: str) -> None:
            async with semaphore:
                try:
                    async with asyncio.timeout(self.symbol_timeout_seconds):
                        per_symbol[index] = await self._analyze_symbol(
                            symbol,
                            risk_meter,
                            quote=preloaded_quotes.get(symbol),
                        )
                except TimeoutError:
                    per_symbol[index] = []
                except Exception:  # noqa: BLE001 - isolate one bad symbol from the full scan
                    per_symbol[index] = []

        # TaskGroup gives structured concurrency: tasks run together and are all accounted for
        # before aggregation. Scheduling continues immediately while earlier symbols are working.
        async with asyncio.TaskGroup() as task_group:
            for index, symbol in enumerate(symbols):
                task_group.create_task(analyze(index, symbol), name=f"nancy-scan:{symbol}")

        opportunities = [
            opportunity
            for result in per_symbol
            for opportunity in (result or [])
        ]
        return sorted(opportunities, key=lambda item: item.score, reverse=True), len(symbols)

    async def _bulk_quotes_if_available(self, symbols: list[str]) -> dict[str, Quote]:
        bulk_method = getattr(self.market_data, "get_quotes_bulk", None)
        if not callable(bulk_method):
            return {}
        try:
            async with asyncio.timeout(self.symbol_timeout_seconds):
                result = await bulk_method(symbols)
            return result if isinstance(result, dict) else {}
        except Exception:  # noqa: BLE001 - per-symbol fallback remains available
            return {}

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
        context = StrategyContext(quote=quote, bars=bars, trend=trend, chart=chart)
        signals = self.strategies.generate_signals(context)
        provenance = InformationProvenance(
            source="market_data:alpaca_or_demo",
            public_status=InformationStatus.PUBLIC,
            verification_status="verified_public_market_data",
            reliability=0.65,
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
        max_concurrency=settings.nancy_parallel_scan_workers,
        symbol_timeout_seconds=settings.nancy_symbol_analysis_timeout_seconds,
    )
