import asyncio

from app.adapters.market_data.base import MarketDataProvider
from app.adapters.market_data.evidence import PublicEvidenceEngine, PublicMarketEvidence
from app.config import Settings
from app.domain.bar_utils import resample_bars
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

# Compatibility/public classification retained for diagnostics and older integrations. These
# strategies are no longer blanket-dropped by the scanner: their own evidence requirements and
# scanner execution gates determine whether they can reach the portfolio decision layer.
DATA_DEPENDENT_STRATEGIES_WITHOUT_ADAPTER = {
    "earnings-momentum",
    "catalyst-momentum",
    "news-momentum",
    "bullish-options-momentum",
    "bearish-options-momentum",
}

OPTION_DIRECTIONS = {
    SignalDirection.LONG_CALL,
    SignalDirection.LONG_PUT,
    SignalDirection.DEBIT_CALL_SPREAD,
    SignalDirection.DEBIT_PUT_SPREAD,
}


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


class MarketScanner:
    """Concurrent market-perception layer.

    Symbol research is intentionally parallel because quote/bar/network work is I/O bound and
    independent by symbol. Portfolio allocation remains outside this class so multiple symbol
    workers can never reserve the same buying power or risk budget independently.
    """

    def __init__(
        self,
        market_data: MarketDataProvider,
        strategies: StrategyRegistry,
        trend_engine: TrendIntelligenceEngine,
        chart_engine: ChartIntelligenceEngine,
        scorer: OpportunityScorer,
        composite_engine: CompositeOpportunityEngine,
        evidence_engine: PublicEvidenceEngine | None = None,
        market_clock: MarketClock | None = None,
        parallel_scan_concurrency: int = 12,
        failure_ratio_halt: float = 0.50,
    ) -> None:
        self.market_data = market_data
        self.strategies = strategies
        self.trend_engine = trend_engine
        self.chart_engine = chart_engine
        self.scorer = scorer
        self.composite_engine = composite_engine
        resolved_settings = getattr(market_data, "settings", None) or Settings()
        self.evidence_engine = evidence_engine or PublicEvidenceEngine(
            resolved_settings, market_data
        )
        self.market_clock = market_clock
        self.parallel_scan_concurrency = max(1, parallel_scan_concurrency)
        self.failure_ratio_halt = max(0.10, min(1.0, failure_ratio_halt))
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
        if not symbols:
            return [], 0

        benchmark_bars = await self.market_data.get_bars(
            "SPY", timeframe="1Min", limit=180
        )
        benchmark_frames = (
            _intraday_frames(benchmark_bars) if len(benchmark_bars) >= 3 else {}
        )
        semaphore = asyncio.Semaphore(self.parallel_scan_concurrency)
        tasks = [
            asyncio.create_task(
                self._scan_symbol(
                    symbol,
                    risk_meter=risk_meter,
                    benchmark_frames=benchmark_frames,
                    semaphore=semaphore,
                )
            )
            for symbol in symbols
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        failures = [result for result in results if isinstance(result, BaseException)]
        if failures and (len(failures) / len(symbols)) >= self.failure_ratio_halt:
            first = failures[0]
            raise RuntimeError(
                "Parallel market scan failed closed because too many symbol workers failed "
                f"({len(failures)}/{len(symbols)}); first error={first.__class__.__name__}"
            ) from first
        opportunities: list[Opportunity] = []
        for result in results:
            if isinstance(result, BaseException):
                continue
            opportunities.extend(result)
        return sorted(opportunities, key=lambda item: item.score, reverse=True), len(symbols)

    async def _scan_symbol(
        self,
        symbol: str,
        *,
        risk_meter: int,
        benchmark_frames: dict,
        semaphore: asyncio.Semaphore,
    ) -> list[Opportunity]:
        async with semaphore:
            quote = await self.market_data.get_quote(symbol)
            if quote.last <= 3 or quote.spread_pct > 0.03 or quote.volume < 100_000:
                return []
            bars = await self.market_data.get_bars(symbol, timeframe="1Min", limit=180)
            if len(bars) < 3:
                return []
            _apply_real_minute_volume_context(quote, bars)
            bars_by_timeframe = _intraday_frames(bars)
            trend = self.trend_engine.score(
                symbol,
                bars_by_timeframe,
                None if symbol == "SPY" else benchmark_frames,
            )
            chart = self.chart_engine.analyze(symbol, bars[-60:])
            try:
                evidence = await self.evidence_engine.for_symbol(
                    symbol,
                    underlying_price=(
                        quote.last if trend.score >= 80 and chart.score >= 70 else None
                    ),
                )
            except Exception:  # noqa: BLE001 - optional evidence is fail-closed
                evidence = PublicMarketEvidence(symbol=symbol, as_of=quote.timestamp)
                evidence.limitations.append("Optional public evidence lookup failed closed")
            context = StrategyContext(
                quote=quote,
                bars=bars,
                trend=trend,
                chart=chart,
                catalyst_score=evidence.catalyst_score if evidence.news_verified else 0,
                news_score=evidence.news_score if evidence.news_verified else 0,
                earnings_score=evidence.earnings_score if evidence.news_verified else 0,
                options_score=evidence.option_snapshot.score,
                # Option research can inform diagnostics, but no option signal reaches the
                # trading layer until an actual executable option quote is available.
                options_execution_available=False,
                option_contract_symbol=evidence.option_snapshot.contract_symbol,
            )
            signals = self.strategies.generate_signals(context)
            signals = [
                signal
                for signal in signals
                if signal.direction not in OPTION_DIRECTIONS
                or (
                    context.options_execution_available
                    and bool(context.option_contract_symbol)
                )
            ]
            evidence_timestamp = max(
                (item.timestamp for item in evidence.items if item.timestamp <= evidence.as_of),
                default=None,
            )
            provenance = InformationProvenance(
                source=getattr(
                    self.market_data,
                    "data_source_label",
                    getattr(self.market_data, "historical_data_source", "market_data:unknown"),
                ),
                publication_timestamp=evidence_timestamp,
                public_status=InformationStatus.PUBLIC,
                verification_status=(
                    "verified_public_market_and_timestamped_evidence"
                    if evidence.news_verified or evidence.sec_verified or evidence.macro_verified
                    else "verified_public_market_data"
                ),
                reliability=0.70 if evidence.news_verified else 0.65,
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
        evidence_engine=PublicEvidenceEngine(settings, market_data),
        market_clock=MarketClock(settings),
        parallel_scan_concurrency=settings.nancy_parallel_scan_concurrency,
        failure_ratio_halt=settings.nancy_parallel_scan_failure_ratio_halt,
    )
