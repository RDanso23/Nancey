from collections import Counter
from types import SimpleNamespace

from app.config import Settings
from app.domain.enums import SignalDirection
from app.domain.schemas import CompositeOpportunity, Quote
from app.services.alpha_brain import SetupStats
from app.services.alpha_calibration import (
    CalibratedAlphaMarketScanner,
    ShadowLearningAlphaBrain,
)


def opportunity() -> CompositeOpportunity:
    quote = Quote(
        symbol="NVDA",
        bid=99.98,
        ask=100.02,
        last=100.0,
        volume=2_000_000,
        avg_volume=1_000_000,
    )
    return CompositeOpportunity.model_construct(
        symbol="NVDA",
        ticker="NVDA",
        direction=SignalDirection.LONG,
        score=88,
        composite_opportunity_score=88,
        opportunity_score=88,
        trend_score=86,
        chart_score=82,
        catalyst_score=0,
        execution_score=90,
        execution_quality_score=90,
        risk_meter=20,
        high_conviction_candidate=False,
        strategy="relative_strength, trend, vwap",
        thesis="shadow learning test",
        quote=quote,
        trend_regime="bullish",
        stop=98.0,
        proposed_entry=100.02,
        targets=[],
        expected_slippage=0.0,
        independent_confirmation_count=4,
        confirming_signals=[SimpleNamespace(score=90.0)],
        conflicting_signals=[],
    )


def shadow_scanner() -> CalibratedAlphaMarketScanner:
    settings = Settings()
    scanner = object.__new__(CalibratedAlphaMarketScanner)
    scanner.settings = settings
    scanner.alpha = ShadowLearningAlphaBrain(settings)
    scanner.calibration_assessments = 0
    scanner.calibration_passes = 0
    scanner.calibration_rejections = Counter()
    scanner._shadow_pending = {}
    scanner._shadow_last_registered = {}
    scanner.shadow_registered = 0
    scanner.shadow_settled = 0
    scanner.shadow_dropped = 0
    scanner.alpha.features["NVDA"] = {
        "atr_pct": 0.01,
        "mom5": 0.004,
        "mom15": 0.009,
        "volume_accel": 1.4,
        "rvol": 2.0,
        "vwap": 99.4,
        "support": 98.0,
        "resistance": 100.5,
        "regime": "bullish",
        "benchmark_available": True,
        "relative_strength_5m": 0.003,
        "relative_strength_15m": 0.006,
        "spy_return_15m": 0.002,
        "qqq_return_15m": 0.002,
    }
    return scanner


def test_shadow_outcome_is_separate_and_deduplicated() -> None:
    brain = ShadowLearningAlphaBrain(Settings())

    assert brain.record_shadow_outcome(
        observation_id="NVDA:one",
        fingerprint="setup-a",
        strategy="trend",
        outcome_r=0.6,
    )
    assert not brain.record_shadow_outcome(
        observation_id="NVDA:one",
        fingerprint="setup-a",
        strategy="trend",
        outcome_r=-1.0,
    )

    stats = brain.shadow_setup_stats["setup-a"]
    assert stats.sample_size == 1
    assert stats.wins == 1
    assert stats.expectancy_r == 0.6
    assert brain.setup_stats["setup-a"].sample_size == 0
    assert brain.shadow_outcomes_recorded == 1


def test_negative_matured_shadow_evidence_blocks_without_changing_hard_risk() -> None:
    scanner = shadow_scanner()
    candidate = opportunity()
    initial_stop = candidate.stop
    fingerprint = scanner.alpha.apply_assessment(candidate).fingerprint
    scanner.alpha.shadow_setup_stats[fingerprint] = SetupStats(
        sample_size=20,
        wins=3,
        sum_r=-5.0,
        gross_win_r=0.8,
        gross_loss_r=5.8,
    )

    assert scanner._profit_quality_pass(candidate) is False
    assessment = scanner.alpha.last_assessments["NVDA"]
    assert "shadow circuit breaker" in assessment.reason
    assert candidate.stop == initial_stop
    assert scanner.shadow_registered == 1


def test_shadow_status_never_counts_observations_as_executed_trades() -> None:
    brain = ShadowLearningAlphaBrain(Settings())
    brain.record_shadow_outcome(
        observation_id="AMD:one",
        fingerprint="setup-b",
        strategy="breakout",
        outcome_r=-0.4,
    )

    status = brain.status()
    assert status["learning"]["completed_trades_learned"] == 0
    assert status["shadow_learning"]["outcomes_recorded"] == 1
    assert "separate from executed trades" in status["shadow_learning"]["policy"]
