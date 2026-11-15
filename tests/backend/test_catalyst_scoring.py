from datetime import UTC, datetime

from app.domain.enums import InformationStatus, SignalDirection
from app.domain.provenance import InformationProvenanceEngine
from app.domain.schemas import (
    ChartSignal,
    InformationProvenance,
    Quote,
    StrategySignal,
    TrendScore,
)
from app.domain.scoring import OpportunityScorer


def _inputs(metadata=None, provenance=None):
    signal = StrategySignal(
        strategy="momentum",
        symbol="MSFT",
        direction=SignalDirection.LONG,
        confidence=95,
        thesis="test",
        metadata=metadata or {},
    )
    trend = TrendScore(
        symbol="MSFT",
        score=96,
        timeframe_scores={"1m": 96},
        relative_strength=0.9,
        regime_note="bullish",
    )
    chart = ChartSignal(
        symbol="MSFT",
        confirmation="STRONG",
        patterns=["breakout_pressure", "vwap_reclaim_or_hold"],
        score=92,
    )
    quote = Quote(
        symbol="MSFT",
        bid=100.0,
        ask=100.1,
        last=100.05,
        volume=2_000_000,
        avg_volume=500_000,
        timestamp=datetime.now(tz=UTC),
    )
    provenance = provenance or InformationProvenance(
        source="market_data:alpaca",
        public_status=InformationStatus.PUBLIC,
        reliability=0.95,
    )
    return signal, trend, chart, quote, provenance


def test_generic_market_data_reliability_does_not_create_catalyst_score():
    scorer = OpportunityScorer(InformationProvenanceEngine())
    signal, trend, chart, quote, provenance = _inputs()

    opportunity = scorer.score(signal, trend, chart, quote, provenance, risk_meter=10)

    assert opportunity.catalyst_score == 0
    assert opportunity.high_conviction_candidate is False


def test_verified_public_catalyst_metadata_can_contribute_score():
    scorer = OpportunityScorer(InformationProvenanceEngine())
    signal, trend, chart, quote, provenance = _inputs(
        metadata={"catalyst_verified": True, "catalyst_score": 82}
    )

    opportunity = scorer.score(signal, trend, chart, quote, provenance, risk_meter=10)

    assert opportunity.catalyst_score == 82


def test_unverified_or_mnpi_catalyst_is_zero_even_when_metadata_claims_verified():
    scorer = OpportunityScorer(InformationProvenanceEngine())
    provenance = InformationProvenance(
        source="unknown_tip",
        public_status=InformationStatus.UNVERIFIED,
        possible_mnpi=True,
        reliability=1.0,
    )
    signal, trend, chart, quote, provenance = _inputs(
        metadata={"catalyst_verified": True, "catalyst_score": 100},
        provenance=provenance,
    )

    opportunity = scorer.score(signal, trend, chart, quote, provenance, risk_meter=10)

    assert opportunity.catalyst_score == 0
    assert opportunity.high_conviction_candidate is False


def test_bad_catalyst_metadata_fails_closed():
    scorer = OpportunityScorer(InformationProvenanceEngine())
    signal, trend, chart, quote, provenance = _inputs(
        metadata={"catalyst_verified": True, "catalyst_score": "not-a-number"}
    )

    opportunity = scorer.score(signal, trend, chart, quote, provenance, risk_meter=10)

    assert opportunity.catalyst_score == 0
