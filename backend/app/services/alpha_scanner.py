from __future__ import annotations

from app.adapters.market_data.base import MarketDataProvider
from app.config import Settings
from app.domain.chart import ChartIntelligenceEngine
from app.domain.composite import CompositeOpportunityEngine
from app.domain.enums import InformationStatus
from app.domain.provenance import InformationProvenanceEngine
from app.domain.schemas import (
    AccountSnapshot,
    Bar,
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
from app.services.evidence_hooks import encoded_arguments, observe
from app.services.market_clock import MarketClock
from app.services.scanner import MarketScanner

CATALYST_STRATEGIES = {
    "earnings-momentum",
    "catalyst-momentum",
    "news-momentum",
}
BENCHMARK_SYMBOLS = ("SPY", "QQQ")
CONTINUATION_FAMILIES = {"momentum", "breakout", "trend", "relative_strength"}


class AlphaMarketScanner(MarketScanner):
    """MarketScanner with EV gating, true relative strength, learning and catalysts."""

    def __init__(self, *args, alpha: AlphaIntelligenceBrain, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.alpha = alpha
        self._benchmark_context: dict[str, float | bool] = {
            "available": False,
            "return_5m": 0.0,
            "return_15m": 0.0,
            "spy_15m": 0.0,
            "qqq_15m": 0.0,
        }

    async def scan_raw(
        self,
        account: AccountSnapshot,
        positions: list[Position],
        risk_meter: int,
        limit: int = 30,
    ) -> tuple[list[Opportunity], int]:
        await self._prepare_benchmark_context()
        return await super().scan_raw(account, positions, risk_meter, limit)

    async def _prepare_benchmark_context(self) -> None:
        """Snapshot only benchmark bars visible at the current market/replay timestamp."""
        try:
            bars_by_symbol = {
                symbol: await self.market_data.get_bars(symbol, limit=30)
                for symbol in BENCHMARK_SYMBOLS
            }
            if any(len(bars_by_symbol[symbol]) < 16 for symbol in BENCHMARK_SYMBOLS):
                raise ValueError("insufficient benchmark history")
            spy_5 = self._bar_return(bars_by_symbol["SPY"], 5)
            spy_15 = self._bar_return(bars_by_symbol["SPY"], 15)
            qqq_5 = self._bar_return(bars_by_symbol["QQQ"], 5)
            qqq_15 = self._bar_return(bars_by_symbol["QQQ"], 15)
            self._benchmark_context = {
                "available": True,
                "return_5m": (spy_5 + qqq_5) / 2,
                "return_15m": (spy_15 + qqq_15) / 2,
                "spy_15m": spy_15,
                "qqq_15m": qqq_15,
            }
        except Exception:  # noqa: BLE001 - relative-strength confirmation fails closed
            self._benchmark_context = {
                "available": False,
                "return_5m": 0.0,
                "return_15m": 0.0,
                "spy_15m": 0.0,
                "qqq_15m": 0.0,
            }

    @staticmethod
    def _bar_return(bars: list[Bar], periods: int) -> float:
        if len(bars) <= periods or bars[-periods - 1].close <= 0:
            return 0.0
        return bars[-1].close / bars[-periods - 1].close - 1

    def _true_relative_strength(
        self,
        bars: list[Bar],
    ) -> dict[str, float | bool]:
        available = bool(self._benchmark_context.get("available")) and len(bars) >= 16
        if not available:
            return {
                "available": False,
                "stock_5m": 0.0,
                "stock_15m": 0.0,
                "benchmark_5m": 0.0,
                "benchmark_15m": 0.0,
                "relative_5m": 0.0,
                "relative_15m": 0.0,
                "passes": False,
            }
        stock_5 = self._bar_return(bars, 5)
        stock_15 = self._bar_return(bars, 15)
        benchmark_5 = float(self._benchmark_context["return_5m"])
        benchmark_15 = float(self._benchmark_context["return_15m"])
        relative_5 = stock_5 - benchmark_5
        relative_15 = stock_15 - benchmark_15
        min_5 = float(getattr(self.settings, "nancy_alpha_relative_strength_min_5m", 0.0))
        min_15 = float(
            getattr(self.settings, "nancy_alpha_relative_strength_min_15m", 0.001)
        )
        return {
            "available": True,
            "stock_5m": stock_5,
            "stock_15m": stock_15,
            "benchmark_5m": benchmark_5,
            "benchmark_15m": benchmark_15,
            "relative_5m": relative_5,
            "relative_15m": relative_15,
            "passes": relative_5 >= min_5 and relative_15 >= min_15,
        }

    def _continuation_context_pass(
        self,
        tokens: set[str],
        feature: dict[str, float | str | bool | None],
        has_verified_catalyst: bool,
    ) -> bool:
        """Require benchmark outperformance for continuation; be stricter in broad selloffs."""
        if not (tokens & CONTINUATION_FAMILIES):
            return True
        if not bool(feature.get("benchmark_available")):
            return False
        relative_5 = float(feature.get("relative_strength_5m") or 0.0)
        relative_15 = float(feature.get("relative_strength_15m") or 0.0)
        min_5 = float(getattr(self.settings, "nancy_alpha_relative_strength_min_5m", 0.0))
        min_15 = float(
            getattr(self.settings, "nancy_alpha_relative_strength_min_15m", 0.001)
        )
        if relative_5 < min_5 or relative_15 < min_15:
            return False

        headwind = float(
            getattr(self.settings, "nancy_alpha_benchmark_headwind_15m", -0.002)
        )
        broad_selloff = (
            float(feature.get("spy_return_15m") or 0.0) <= headwind
            and float(feature.get("qqq_return_15m") or 0.0) <= headwind
        )
        if not broad_selloff or has_verified_catalyst:
            return True

        strong_rs = float(
            getattr(self.settings, "nancy_alpha_headwind_relative_strength_15m", 0.003)
        )
        return "breakout" in tokens and relative_15 >= strong_rs

    def _strategy_is_suppressed(self, strategy: str) -> bool:
        """Two-stage past-only circuit breaker for demonstrably negative strategies."""
        stats = self.alpha.strategy_stats.get(strategy)
        if not stats:
            return False
        catastrophic = (
            stats.sample_size >= 8
            and stats.expectancy_r <= -0.12
            and stats.profit_factor < 0.35
        )
        persistent = (
            stats.sample_size >= 12
            and stats.expectancy_r <= -0.06
            and stats.profit_factor < 0.75
        )
        return catastrophic or persistent

    def _profit_quality_pass(self, opportunity: CompositeOpportunity) -> bool:
        if not super()._profit_quality_pass(opportunity):
            return False
        if not bool(getattr(self.settings, "nancy_alpha_brain_enabled", True)):
            return True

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

        strategy_suppressed = self._strategy_is_suppressed(opportunity.strategy)
        feature = self.alpha.features.get(opportunity.symbol, {})
        catalyst = self.alpha.catalyst_context(
            opportunity.symbol,
            opportunity.direction,
            opportunity.quote.timestamp,
        )
        tokens = {part.strip() for part in opportunity.strategy.split(",") if part.strip()}
        has_structure = "vwap" in tokens or "breakout" in tokens
        has_verified_catalyst = catalyst["aligned_score"] >= 55
        continuation_context_pass = self._continuation_context_pass(
            tokens,
            feature,
            has_verified_catalyst,
        )

        unstructured_momentum = (
            "momentum" in tokens
            and not has_structure
            and not has_verified_catalyst
        )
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
            and continuation_context_pass
            and not unstructured_momentum
            and not low_energy_block
        )
        if strategy_suppressed:
            assessment.reason = "past-only circuit breaker suppressed negative strategy"
        elif not continuation_context_pass:
            assessment.reason = (
                "continuation lacks true SPY/QQQ relative strength or sufficient selloff edge"
            )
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
        await self._prepare_benchmark_context()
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
        observe(self.market_data, "feature.input", lambda: encoded_arguments((symbol, quote, bars, trend, chart), {}))
        self.alpha.observe_market(symbol, quote, bars, trend, chart)
        observe(self.market_data, "feature.output", lambda: {"symbol": symbol, "values": self.alpha.features[symbol].copy()})
        true_rs = self._true_relative_strength(bars)
        self.alpha.features[symbol].update(
            {
                "benchmark_available": bool(true_rs["available"]),
                "benchmark_return_5m": float(true_rs["benchmark_5m"]),
                "benchmark_return_15m": float(true_rs["benchmark_15m"]),
                "spy_return_15m": float(self._benchmark_context.get("spy_15m") or 0.0),
                "qqq_return_15m": float(self._benchmark_context.get("qqq_15m") or 0.0),
                "relative_strength_5m": float(true_rs["relative_5m"]),
                "relative_strength_15m": float(true_rs["relative_15m"]),
            }
        )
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
            signal.metadata["benchmark_context"] = dict(self._benchmark_context)
            signal.metadata["true_relative_strength"] = dict(true_rs)
            aligned = catalyst["aligned_score"] >= catalyst_threshold
            if signal.strategy in CATALYST_STRATEGIES and not aligned:
                continue
            if signal.strategy == "relative-strength" and not bool(true_rs["passes"]):
                continue
            if aligned:
                signal.metadata["catalyst_verified"] = True
                signal.metadata["catalyst_score"] = catalyst["aligned_score"]
                signal.metadata["catalyst_headlines"] = catalyst["summaries"]
            verified_signals.append(signal)

        provenance = InformationProvenance(
            source="market_data:alpaca_or_demo+public_catalyst_brain+spy_qqq_benchmark",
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
