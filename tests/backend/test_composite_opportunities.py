from datetime import UTC, datetime, timedelta

from app.config import Settings
from app.domain.composite import CompositeOpportunityEngine
from app.domain.enums import DecisionReasonCode, InformationStatus, SignalDirection
from app.domain.schemas import (
    AccountSnapshot,
    InformationProvenance,
    Opportunity,
    Quote,
)
from app.services.trading_engine import NancyRuntime


def make_raw_opportunity(
    strategy: str,
    score: int = 92,
    direction: SignalDirection = SignalDirection.LONG,
    quote_timestamp: datetime | None = None,
) -> Opportunity:
    return Opportunity(
        symbol="MSFT",
        direction=direction,
        score=score,
        trend_score=91,
        chart_score=90,
        catalyst_score=70,
        execution_score=95,
        risk_meter=15,
        strategy=strategy,
        thesis=f"{strategy} signal",
        quote=Quote(
            symbol="MSFT",
            bid=100,
            ask=100.2,
            last=100.1,
            volume=1_000_000,
            avg_volume=400_000,
            timestamp=quote_timestamp or datetime.now(tz=UTC),
        ),
        provenance=InformationProvenance(
            source="market_data",
            public_status=InformationStatus.PUBLIC,
            reliability=0.8,
        ),
    )


def test_one_ticker_with_eight_strategy_detections_becomes_one_composite_opportunity():
    engine = CompositeOpportunityEngine()
    raw = [
        make_raw_opportunity("momentum"),
        make_raw_opportunity("trend-following"),
        make_raw_opportunity("relative-strength"),
        make_raw_opportunity("breakout"),
        make_raw_opportunity("opening-range-breakout"),
        make_raw_opportunity("gap-continuation"),
        make_raw_opportunity("vwap-continuation"),
        make_raw_opportunity("bullish-options-momentum"),
    ]

    composites, metrics = engine.aggregate(raw)

    assert len(composites) == 1
    assert composites[0].ticker == "MSFT"
    assert composites[0].raw_strategy_signal_count == 8
    assert metrics.raw_strategy_signals == 8


def test_correlated_strategies_do_not_count_as_eight_independent_confirmations():
    engine = CompositeOpportunityEngine()
    raw = [
        make_raw_opportunity("momentum"),
        make_raw_opportunity("trend-following"),
        make_raw_opportunity("relative-strength"),
        make_raw_opportunity("breakout"),
        make_raw_opportunity("opening-range-breakout"),
        make_raw_opportunity("gap-continuation"),
        make_raw_opportunity("vwap-continuation"),
        make_raw_opportunity("bullish-options-momentum"),
    ]

    composite = engine.aggregate(raw)[0][0]

    assert composite.independent_confirmation_count < len(raw)
    assert composite.raw_strategy_signal_count == 8
    assert composite.raw_strategy_signals
    assert "breakout" in composite.opportunity_score_breakdown.family_contributions


def test_momentum_and_trend_are_one_independent_evidence_group():
    engine = CompositeOpportunityEngine()
    raw = [
        make_raw_opportunity("momentum"),
        make_raw_opportunity("trend-following"),
    ]

    composite = engine.aggregate(raw)[0][0]

    assert composite.independent_confirmation_count == 1


def test_breakout_vwap_and_chart_pattern_are_one_independent_evidence_group():
    engine = CompositeOpportunityEngine()
    raw = [
        make_raw_opportunity("breakout"),
        make_raw_opportunity("vwap-continuation"),
        make_raw_opportunity("gap-continuation"),
    ]

    composite = engine.aggregate(raw)[0][0]

    assert composite.independent_confirmation_count == 1


def test_orcl_style_stack_counts_three_independent_groups_not_five():
    engine = CompositeOpportunityEngine()
    raw = [
        make_raw_opportunity("momentum"),
        make_raw_opportunity("breakout"),
        make_raw_opportunity("trend-following"),
        make_raw_opportunity("vwap-continuation"),
        make_raw_opportunity("relative-strength"),
    ]

    composite = engine.aggregate(raw)[0][0]

    assert composite.independent_confirmation_count == 3
    assert composite.raw_strategy_signal_count == 5


def test_catalyst_and_options_add_genuinely_independent_evidence_groups():
    engine = CompositeOpportunityEngine()
    raw = [
        make_raw_opportunity("momentum"),
        make_raw_opportunity("breakout"),
        make_raw_opportunity("relative-strength"),
        make_raw_opportunity("earnings-momentum"),
        make_raw_opportunity("bullish-options-momentum"),
    ]

    composite = engine.aggregate(raw)[0][0]

    assert composite.independent_confirmation_count == 5


def test_conflicting_signals_reduce_confidence():
    engine = CompositeOpportunityEngine()
    confirming_raw = [
        make_raw_opportunity("momentum"),
        make_raw_opportunity("breakout"),
        make_raw_opportunity("gap-continuation"),
        make_raw_opportunity("vwap-continuation"),
    ]
    conflicting_raw = confirming_raw + [
        make_raw_opportunity("gap-fade", score=90),
        make_raw_opportunity("vwap-reversal", score=90),
    ]

    clean = engine.aggregate(confirming_raw)[0][0]
    conflicted = engine.aggregate(conflicting_raw)[0][0]

    assert conflicted.conflicting_signals
    assert conflicted.confidence < clean.confidence
    assert conflicted.opportunity_score_breakdown.conflict_penalty > 0
    assert DecisionReasonCode.CONFLICTING_SIGNALS in conflicted.rejection_reason_codes
    assert "Conflicts reduced confidence" in conflicted.thesis


def test_stale_quote_data_fails_closed_and_is_not_executable():
    engine = CompositeOpportunityEngine(
        freshness_thresholds={"quotes": 30, "bars": 180},
    )
    raw = [
        make_raw_opportunity(
            "momentum",
            score=99,
            quote_timestamp=datetime.now(tz=UTC) - timedelta(seconds=45),
        )
    ]

    composite = engine.aggregate(raw)[0][0]

    assert composite.data_freshness.stale is True
    assert composite.approval_status == "rejected"
    assert DecisionReasonCode.DATA_STALE in composite.rejection_reason_codes
    assert composite.lifecycle[-1] == "REJECTED"


def test_duplicate_correlated_strategies_cannot_create_turbo_or_high_conviction():
    engine = CompositeOpportunityEngine()
    raw = [make_raw_opportunity("momentum", score=99) for _ in range(12)]

    composite = engine.aggregate(raw)[0][0]

    assert composite.independent_confirmation_count == 1
    assert composite.classification == "normal"
    assert composite.high_conviction_eligible is False
    assert composite.opportunity_score_breakdown.duplicate_signal_penalty > 0
    assert composite.opportunity_score_breakdown.family_contributions["momentum"] <= 16


def test_market_closed_composite_is_watch_only_and_cannot_reach_execution():
    runtime = NancyRuntime(Settings())
    opportunity = CompositeOpportunityEngine().aggregate([make_raw_opportunity("momentum")])[0][0]

    enriched = runtime._apply_approval_context(
        opportunity,
        AccountSnapshot(),
        [],
        trades_today=0,
        orders_allowed=False,
    )

    assert enriched.approval_status == "watching"
    assert DecisionReasonCode.MARKET_CLOSED in enriched.rejection_reason_codes
    assert "APPROVED" not in [state.value if hasattr(state, "value") else state for state in enriched.lifecycle]
