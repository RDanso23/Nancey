from datetime import UTC, datetime, timedelta

from app.config import Settings
from app.domain.enums import JournalDecision, SignalDirection
from app.domain.schemas import Bar, ManagedPosition, Quote, TradeJournalEntry
from app.services.alpha_brain import AlphaIntelligenceBrain, SetupStats
from app.services.alpha_realtime import AlphaRealtimeEventBrain
from app.services.alpha_scanner import AlphaMarketScanner


def quote(symbol: str = "NVDA", last: float = 100.0) -> Quote:
    return Quote(
        symbol=symbol,
        bid=last - 0.02,
        ask=last + 0.02,
        last=last,
        volume=2_000_000,
        avg_volume=1_000_000,
        timestamp=datetime(2026, 8, 17, 15, 0, tzinfo=UTC),
    )


def bars(symbol: str = "NVDA", start: float = 100.0) -> list[Bar]:
    now = datetime(2026, 8, 17, 14, 30, tzinfo=UTC)
    output = []
    for index in range(30):
        close = start + index * 0.12
        output.append(
            Bar(
                symbol=symbol,
                timestamp=now + timedelta(minutes=index),
                open=close - 0.08,
                high=close + 0.25,
                low=close - 0.25,
                close=close,
                volume=100_000 + index * 5_000,
            )
        )
    return output


def test_positive_public_news_aligns_with_long_direction() -> None:
    brain = AlphaIntelligenceBrain(Settings())
    timestamp = datetime(2026, 8, 17, 15, 0, tzinfo=UTC)
    events = brain.ingest_news(
        event_id="news-1",
        symbols=["NVDA"],
        headline="NVDA raises guidance after record revenue",
        summary="Management raises outlook on accelerating demand.",
        source="test_public_news",
        timestamp=timestamp,
    )
    assert events
    context = brain.catalyst_context(
        "NVDA",
        SignalDirection.LONG,
        timestamp + timedelta(seconds=5),
    )
    assert context["verified"] is True
    assert context["aligned_score"] >= 55
    assert context["adverse_score"] == 0


def test_dilutive_sec_filing_is_adverse_to_long() -> None:
    brain = AlphaIntelligenceBrain(Settings())
    timestamp = datetime(2026, 8, 17, 15, 0, tzinfo=UTC)
    event = brain.ingest_sec_filing(
        event_id="sec-1",
        symbol="AMD",
        form="S-3",
        timestamp=timestamp,
        url="https://www.sec.gov/example",
    )
    assert event is not None
    assert event.verified_public is True
    context = brain.catalyst_context(
        "AMD",
        SignalDirection.LONG,
        timestamp + timedelta(seconds=2),
    )
    assert context["adverse_score"] >= 55


def test_setup_learning_records_expectancy_and_can_be_reset() -> None:
    brain = AlphaIntelligenceBrain(Settings())
    for index in range(12):
        entry = TradeJournalEntry(
            id=f"trade-{index}",
            ticker="NVDA",
            side="long",
            setup_type="momentum",
            decision=JournalDecision.EXITED,
            opportunity_score=85,
            entry_proposal={
                "price": 100.0,
                "quote": quote().model_dump(mode="json"),
            },
            stop=96.0,
            pnl_pct=-0.04,
            holding_time_seconds=900,
            scanner_context={"alpha": {"fingerprint": "momentum|sample"}},
        )
        brain.record_trade(entry)
    status = brain.status()
    assert status["learning"]["completed_trades_learned"] == 12
    assert status["learning"]["top_setups"][0]["expectancy_r"] == -1.0
    brain.reset_learning()
    assert brain.status()["learning"]["completed_trades_learned"] == 0


def test_adaptive_exit_protects_profit_and_requests_partial() -> None:
    brain = AlphaIntelligenceBrain(Settings())
    managed = ManagedPosition(
        journal_id="j1",
        symbol="NVDA",
        qty=4,
        entry_price=100.0,
        current_price=103.2,
        stop_price=98.0,
        initial_stop_price=98.0,
        target_price=103.0,
        trailing_stop_price=98.0,
        high_water_mark=103.2,
        low_water_mark=99.5,
        setup_type="momentum",
        opened_at=datetime.now(tz=UTC) - timedelta(minutes=30),
    )
    plan = brain.management_plan(managed, quote(last=103.2), bars(start=100.0))
    assert plan.current_r >= 1.5
    assert plan.take_partial is True
    assert plan.stop_price > 100.0
    assert plan.runner_target_price > 103.2


def test_profit_objectives_are_reported_as_non_chasing_policy() -> None:
    settings = Settings(
        nancy_weekly_profit_objective_usd=250,
        nancy_monthly_profit_objective_usd=1000,
    )
    brain = AlphaIntelligenceBrain(settings)
    status = brain.status()
    assert status["objective"]["weekly_usd"] == 250
    assert status["objective"]["monthly_usd"] == 1000
    assert "never force" in status["objective"]["policy"]


def test_sec_timestamp_parser_accepts_edgar_compact_timestamp() -> None:
    parsed = AlphaRealtimeEventBrain._parse_sec_timestamp("20260817143015")
    assert parsed.tzinfo is not None
    assert parsed.year == 2026
    assert parsed.month == 8


def test_true_relative_strength_requires_stock_to_beat_spy_qqq() -> None:
    scanner = object.__new__(AlphaMarketScanner)
    scanner.settings = Settings()
    scanner._benchmark_context = {
        "available": True,
        "return_5m": 0.001,
        "return_15m": 0.002,
        "spy_15m": 0.0015,
        "qqq_15m": 0.0025,
    }
    strong = scanner._true_relative_strength(bars(start=100.0))
    assert strong["available"] is True
    assert strong["relative_5m"] > 0
    assert strong["relative_15m"] > 0.001
    assert strong["passes"] is True

    scanner._benchmark_context["return_5m"] = 0.02
    scanner._benchmark_context["return_15m"] = 0.03
    weak = scanner._true_relative_strength(bars(start=100.0))
    assert weak["passes"] is False


def test_true_relative_strength_fails_closed_without_benchmark() -> None:
    scanner = object.__new__(AlphaMarketScanner)
    scanner.settings = Settings()
    scanner._benchmark_context = {
        "available": False,
        "return_5m": 0.0,
        "return_15m": 0.0,
        "spy_15m": 0.0,
        "qqq_15m": 0.0,
    }
    context = scanner._true_relative_strength(bars())
    assert context["available"] is False
    assert context["passes"] is False


def test_catastrophic_strategy_is_suppressed_after_eight_past_trades() -> None:
    scanner = object.__new__(AlphaMarketScanner)
    scanner.alpha = AlphaIntelligenceBrain(Settings())
    scanner.alpha.strategy_stats["relative_strength, trend, vwap"] = SetupStats(
        sample_size=8,
        wins=1,
        sum_r=-1.6,
        gross_win_r=0.1,
        gross_loss_r=1.7,
    )
    assert scanner._strategy_is_suppressed("relative_strength, trend, vwap") is True


def test_small_or_mixed_sample_does_not_trigger_fast_suppression() -> None:
    scanner = object.__new__(AlphaMarketScanner)
    scanner.alpha = AlphaIntelligenceBrain(Settings())
    scanner.alpha.strategy_stats["relative_strength, trend, vwap"] = SetupStats(
        sample_size=7,
        wins=3,
        sum_r=-0.8,
        gross_win_r=0.8,
        gross_loss_r=1.6,
    )
    assert scanner._strategy_is_suppressed("relative_strength, trend, vwap") is False


def test_continuation_context_requires_true_benchmark_outperformance() -> None:
    scanner = object.__new__(AlphaMarketScanner)
    scanner.settings = Settings()
    feature = {
        "benchmark_available": True,
        "relative_strength_5m": 0.002,
        "relative_strength_15m": 0.004,
        "spy_return_15m": 0.001,
        "qqq_return_15m": 0.0015,
    }
    assert scanner._continuation_context_pass(
        {"momentum", "trend", "vwap"}, feature, False
    ) is True

    feature["benchmark_available"] = False
    assert scanner._continuation_context_pass(
        {"momentum", "trend", "vwap"}, feature, False
    ) is False


def test_continuation_context_rejects_weak_relative_strength() -> None:
    scanner = object.__new__(AlphaMarketScanner)
    scanner.settings = Settings()
    feature = {
        "benchmark_available": True,
        "relative_strength_5m": -0.001,
        "relative_strength_15m": 0.0005,
        "spy_return_15m": 0.001,
        "qqq_return_15m": 0.001,
    }
    assert scanner._continuation_context_pass(
        {"breakout", "momentum", "trend"}, feature, False
    ) is False


def test_broad_selloff_requires_breakout_and_stronger_relative_strength() -> None:
    scanner = object.__new__(AlphaMarketScanner)
    scanner.settings = Settings()
    feature = {
        "benchmark_available": True,
        "relative_strength_5m": 0.002,
        "relative_strength_15m": 0.004,
        "spy_return_15m": -0.003,
        "qqq_return_15m": -0.0035,
    }
    assert scanner._continuation_context_pass(
        {"momentum", "trend", "vwap"}, feature, False
    ) is False
    assert scanner._continuation_context_pass(
        {"breakout", "momentum", "trend"}, feature, False
    ) is True


def test_verified_catalyst_bypasses_only_extra_selloff_requirement() -> None:
    scanner = object.__new__(AlphaMarketScanner)
    scanner.settings = Settings()
    feature = {
        "benchmark_available": True,
        "relative_strength_5m": 0.001,
        "relative_strength_15m": 0.002,
        "spy_return_15m": -0.004,
        "qqq_return_15m": -0.0045,
    }
    assert scanner._continuation_context_pass(
        {"momentum", "trend", "vwap"}, feature, True
    ) is True

    feature["relative_strength_15m"] = 0.0002
    assert scanner._continuation_context_pass(
        {"momentum", "trend", "vwap"}, feature, True
    ) is False
