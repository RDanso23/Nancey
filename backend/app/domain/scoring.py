from app.domain.enums import InformationStatus, SignalDirection
from app.domain.provenance import InformationProvenanceEngine
from app.domain.schemas import (
    ChartSignal,
    InformationProvenance,
    Opportunity,
    Quote,
    StrategySignal,
    TrendScore,
)


class OpportunityScorer:
    def __init__(self, provenance_engine: InformationProvenanceEngine):
        self.provenance_engine = provenance_engine

    def _verified_catalyst_score(
        self,
        signal: StrategySignal,
        provenance: InformationProvenance,
    ) -> int:
        """Only explicit, verified public catalyst evidence may contribute a catalyst score.

        Generic market-data provenance/reliability is deliberately not treated as a catalyst.
        Future news/earnings/filing adapters can attach `catalyst_verified=True` and a
        numeric `catalyst_score` in signal.metadata after timestamp/public-status checks.
        """
        if (
            provenance.public_status != InformationStatus.PUBLIC
            or provenance.possible_mnpi
        ):
            return 0
        if not signal.metadata.get("catalyst_verified", False):
            return 0
        try:
            score = float(signal.metadata.get("catalyst_score", 0))
        except (TypeError, ValueError):
            return 0
        return max(0, min(100, round(score)))

    def score(
        self,
        signal: StrategySignal,
        trend: TrendScore,
        chart: ChartSignal,
        quote: Quote,
        provenance: InformationProvenance,
        risk_meter: int,
        bar_data_timestamp=None,
    ) -> Opportunity:
        reviewed = self.provenance_engine.evaluate(provenance)
        catalyst_score = self._verified_catalyst_score(signal, reviewed)
        liquidity_score = 100
        if quote.spread_pct > 0.01:
            liquidity_score -= 25
        if quote.relative_volume < 1:
            liquidity_score -= 15
        execution_score = max(0, min(100, liquidity_score))

        directional_bonus = 0
        if (
            signal.direction in {SignalDirection.LONG, SignalDirection.LONG_CALL}
            and trend.score >= 65
        ):
            directional_bonus = 5
        if (
            signal.direction in {SignalDirection.SHORT, SignalDirection.LONG_PUT}
            and trend.score <= 35
        ):
            directional_bonus = 5

        # This blended score is only a quality check for the raw detector candidate.
        # The composite engine performs the final blend. Returning the blended value
        # here as Opportunity.score caused trend/chart/execution to be counted twice.
        raw_quality = (
            signal.confidence * 0.22
            + trend.score * 0.22
            + chart.score * 0.18
            + catalyst_score * 0.16
            + execution_score * 0.14
            + quote.relative_volume * 4
            + directional_bonus
            - risk_meter * 0.14
        )
        quality_score = max(0, min(100, int(raw_quality)))
        high_conviction = (
            quality_score >= 97
            and signal.confidence >= 90
            and trend.score >= 95
            and chart.confirmation == "STRONG"
            and catalyst_score >= 60
            and execution_score >= 90
            and risk_meter <= 24
            and reviewed.public_status == InformationStatus.PUBLIC
        )

        return Opportunity(
            symbol=signal.symbol,
            direction=signal.direction,
            # Raw detector confidence is the strategy evidence. Trend/chart/
            # execution/catalyst are blended exactly once in CompositeOpportunityEngine.
            score=signal.confidence,
            trend_score=trend.score,
            chart_score=chart.score,
            catalyst_score=catalyst_score,
            execution_score=execution_score,
            risk_meter=risk_meter,
            high_conviction_candidate=high_conviction,
            strategy=signal.strategy,
            thesis=signal.thesis,
            quote=quote,
            provenance=reviewed,
            trend_regime=trend.regime_note,
            trend_timeframe_scores=trend.timeframe_scores,
            chart_patterns=chart.patterns,
            support=chart.support,
            resistance=chart.resistance,
            vwap=chart.vwap,
            bar_data_timestamp=bar_data_timestamp,
        )
