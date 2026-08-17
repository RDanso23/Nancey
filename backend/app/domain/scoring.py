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
        catalyst_weight = self.provenance_engine.trading_weight(reviewed)
        catalyst_score = int(catalyst_weight * 100)
        liquidity_score = 100
        if quote.spread_pct > 0.01:
            liquidity_score -= 25
        if quote.relative_volume < 1:
            liquidity_score -= 15
        execution_score = max(0, min(100, liquidity_score))

        if reviewed.public_status != InformationStatus.PUBLIC:
            catalyst_score = 0

        directional_bonus = 0
        if signal.direction in {SignalDirection.LONG, SignalDirection.LONG_CALL} and trend.score >= 65:
            directional_bonus = 5
        if signal.direction in {SignalDirection.SHORT, SignalDirection.LONG_PUT} and trend.score <= 35:
            directional_bonus = 5

        raw = (
            signal.confidence * 0.22
            + trend.score * 0.22
            + chart.score * 0.18
            + catalyst_score * 0.16
            + execution_score * 0.14
            + quote.relative_volume * 4
            + directional_bonus
            - risk_meter * 0.14
        )
        score = max(0, min(100, int(raw)))
        high_conviction = (
            score >= 97
            and trend.score >= 95
            and chart.confirmation == "STRONG"
            and execution_score >= 90
            and risk_meter <= 24
            and reviewed.public_status == InformationStatus.PUBLIC
        )
        return Opportunity(
            symbol=signal.symbol,
            direction=signal.direction,
            score=score,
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
