from datetime import timedelta
from types import SimpleNamespace

from app.config import Settings
from app.domain.enums import JournalDecision, SignalDirection
from app.domain.schemas import CompositeOpportunity, Quote, TradeJournalEntry
from app.services.alpha_brain import AlphaIntelligenceBrain, SetupStats
from app.services.alpha_calibration import CalibratedAlphaMarketScanner


def opportunity(
    *,
    score: int = 88,
    execution_score: int = 90,
    confirmations: int = 4,
) -> CompositeOpportunity:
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
        score=score,
        composite_opportunity_score=score,
        opportunity_score=score,
        trend_score=86,
        chart_score=82,
        catalyst_score=0,
        execution_score=execution_score,
        execution_quality_score=execution_score,
        risk_meter=20,
        high_conviction_candidate=False,
        strategy="relative_strength, trend, vwap",
        thesis="test setup",
        quote=quote,
        trend_regime="bullish",
        stop=98.0,
        proposed_entry=100.02,
        targets=[],
        expected_slippage=0.0,
        independent_confirmation_count=confirmations,
        confirming_signals=[SimpleNamespace(score=90.0)],
        conflicting_signals=[],
    )


def scanner_with_feature(
    *,
    relative_5m: float,
    relative_15m: float,
    volume_accel: float = 1.4,
    atr_pct: float = 0.01,
) -> CalibratedAlphaMarketScanner:
    settings = Settings()
    scanner = object.__new__(CalibratedAlphaMarketScanner)
    scanner.settings = settings
    scanner.alpha = AlphaIntelligenceBrain(settings)
    scanner.calibration_assessments = 0
    scanner.calibration_passes = 0
    scanner.calibration_rejections = __import__("collections").Counter()
    scanner.alpha.features["NVDA"] = {
        "atr_pct": atr_pct,
        "mom5": 0.004,
        "mom15": 0.009,
        "volume_accel": volume_accel,
        "rvol": 2.0,
        "vwap": 99.4,
        "support": 98.0,
        "resistance": 100.5,
        "regime": "bullish",
        "benchmark_available": True,
        "relative_strength_5m": relative_5m,
        "relative_strength_15m": relative_15m,
        "spy_return_15m": 0.002,
        "qqq_return_15m": 0.002,
    }
    return scanner


def test_calibrated_cold_start_rejects_barely_qualified_relative_strength() -> None:
    scanner = scanner_with_feature(relative_5m=0.0006, relative_15m=0.0015)
    candidate = opportunity(score=84, execution_score=85, confirmations=3)

    assert scanner._profit_quality_pass(candidate) is False
    assessment = scanner.alpha.last_assessments["NVDA"]
    assert "cold-start 15m relative strength" in assessment.reason
    assert scanner.alpha.entries_blocked_by_alpha >= 1


def test_calibrated_unproven_setup_cannot_assume_learned_reward() -> None:
    scanner = scanner_with_feature(relative_5m=0.003, relative_15m=0.006)
    candidate = opportunity(score=88, execution_score=90, confirmations=4)

    # A qualifying score is insufficient when the conservative cold-start payoff
    # leaves net expected value below the existing threshold.
    assert scanner._profit_quality_pass(candidate) is False
    assessment = scanner.alpha.last_assessments["NVDA"]
    assert assessment.reason == "calibrated net expected value below threshold"
    assert assessment.expected_value_r < scanner.settings.nancy_alpha_calibrated_min_expected_value_r
    assert candidate.stop == 98.0


def test_calibrated_executed_evidence_allows_strong_edge_without_raising_risk() -> None:
    scanner = scanner_with_feature(relative_5m=0.003, relative_15m=0.006)
    candidate = opportunity(score=88, execution_score=90, confirmations=4)
    fingerprint = scanner.alpha.assess(candidate).fingerprint
    # The positive case needs completed past fills, rather than silently assuming
    # the full learned payoff for an unproven setup.
    for index in range(3):
        scanner.alpha.record_trade(
            TradeJournalEntry(
                id=f"completed-positive-{index}",
                timestamp=candidate.quote.timestamp - timedelta(days=1, minutes=index),
                ticker=candidate.symbol,
                side="long",
                setup_type=candidate.strategy,
                decision=JournalDecision.EXITED,
                entry_proposal={"price": 100.0},
                actual_fill={"price": 100.0, "qty": 10},
                quantity=10,
                stop=98.0,
                risk_amount=20.0,
                realized_pnl=20.0,
                holding_time_seconds=900,
                scanner_context={"alpha": {"fingerprint": fingerprint}},
            )
        )

    assert scanner._profit_quality_pass(candidate) is True
    assessment = scanner.alpha.last_assessments["NVDA"]
    assert assessment.allowed is True
    assert assessment.setup_sample_size == 3
    assert assessment.win_probability >= scanner.settings.nancy_alpha_calibrated_min_win_probability
    assert assessment.expected_value_r >= scanner.settings.nancy_alpha_calibrated_min_expected_value_r
    assert candidate.stop == 98.0


def test_three_trade_negative_fingerprint_triggers_fast_past_only_breaker() -> None:
    scanner = scanner_with_feature(relative_5m=0.003, relative_15m=0.006)
    candidate = opportunity(score=88, execution_score=90, confirmations=4)
    fingerprint = scanner.alpha.apply_assessment(candidate).fingerprint
    scanner.alpha.setup_stats[fingerprint] = SetupStats(
        sample_size=3,
        wins=0,
        sum_r=-0.75,
        gross_win_r=0.0,
        gross_loss_r=0.75,
    )

    assert scanner._profit_quality_pass(candidate) is False
    assert "negative setup fingerprint" in scanner.alpha.last_assessments["NVDA"].reason


def test_four_trade_negative_strategy_triggers_fast_past_only_breaker() -> None:
    scanner = scanner_with_feature(relative_5m=0.003, relative_15m=0.006)
    candidate = opportunity(score=88, execution_score=90, confirmations=4)
    scanner.alpha.strategy_stats[candidate.strategy] = SetupStats(
        sample_size=4,
        wins=1,
        sum_r=-0.6,
        gross_win_r=0.1,
        gross_loss_r=0.7,
    )

    assert scanner._profit_quality_pass(candidate) is False
    assert "negative strategy" in scanner.alpha.last_assessments["NVDA"].reason


def test_late_low_volatility_setup_gets_probability_penalties() -> None:
    scanner = scanner_with_feature(
        relative_5m=0.003,
        relative_15m=0.006,
        volume_accel=1.0,
        atr_pct=0.002,
    )
    candidate = opportunity(score=85, execution_score=82, confirmations=3)
    # Quote timestamps default to the current UTC time. Force Alpha's fingerprint into a
    # late bucket without changing any risk limits by storing an equivalent assessment.
    assessment = scanner.alpha.apply_assessment(candidate)
    assessment.fingerprint = assessment.fingerprint.rsplit("|", 1)[0] + "|late"
    scanner.alpha.last_assessments[candidate.symbol] = assessment

    scanner._profit_quality_pass(candidate)
    calibrated = scanner.alpha.last_assessments["NVDA"]
    assert calibrated.win_probability < 0.50
    assert scanner.calibration_assessments == 1
