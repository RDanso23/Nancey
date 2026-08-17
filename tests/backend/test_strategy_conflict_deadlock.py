from datetime import UTC, datetime

from app.domain.enums import SignalDirection
from app.domain.schemas import Bar, ChartSignal, Quote, TrendScore
from app.domain.strategies import StrategyContext, StrategyRegistry


def make_context(
    *,
    trend_score: int,
    chart_score: int,
    patterns: list[str],
    relative_volume: float = 2.0,
) -> StrategyContext:
    now = datetime.now(tz=UTC)
    quote = Quote(
        symbol="MSFT",
        bid=99.9,
        ask=100.1,
        last=100.0,
        volume=int(1_000_000 * relative_volume),
        avg_volume=1_000_000,
        timestamp=now,
    )
    bars = [
        Bar(
            symbol="MSFT",
            timestamp=now,
            open=99.0,
            high=101.0,
            low=98.5,
            close=100.0,
            volume=1_000_000,
        )
    ]
    trend = TrendScore(
        symbol="MSFT",
        score=trend_score,
        timeframe_scores={"1m": trend_score},
        relative_strength=(trend_score - 50) / 50,
        regime_note="bullish" if trend_score >= 65 else "bearish" if trend_score <= 40 else "mixed",
    )
    chart = ChartSignal(
        symbol="MSFT",
        confirmation="STRONG" if chart_score >= 80 else "PASS" if chart_score >= 65 else "WEAK",
        patterns=patterns,
        support=98.5,
        resistance=101.0,
        vwap=99.5,
        score=chart_score,
    )
    return StrategyContext(quote=quote, bars=bars, trend=trend, chart=chart)


def signal_names(context: StrategyContext) -> set[str]:
    return {signal.strategy for signal in StrategyRegistry().generate_signals(context)}


def test_strong_bullish_context_does_not_generate_opposite_reversal_signals():
    names = signal_names(
        make_context(
            trend_score=88,
            chart_score=82,
            patterns=["breakout_pressure", "vwap_reclaim_or_hold", "higher_high_higher_low"],
            relative_volume=2.0,
        )
    )

    assert "momentum" in names
    assert "breakout" in names
    assert "vwap-continuation" in names
    assert "vwap-reversal" not in names
    assert "mean-reversion" not in names
    assert "bearish-options-momentum" not in names


def test_breakout_requires_breakout_pattern_not_just_high_scores():
    names = signal_names(
        make_context(
            trend_score=90,
            chart_score=85,
            patterns=["vwap_reclaim_or_hold", "higher_high_higher_low"],
            relative_volume=2.0,
        )
    )

    assert "breakout" not in names
    assert "opening-range-breakout" not in names
    assert "volatility-breakout" not in names


def test_mean_reversion_requires_support_test_and_non_breakout_context():
    names = signal_names(
        make_context(
            trend_score=52,
            chart_score=56,
            patterns=["support_test", "below_vwap"],
            relative_volume=1.8,
        )
    )

    assert "mean-reversion" in names
    assert "vwap-reversal" in names
    assert "breakout" not in names
    assert "vwap-continuation" not in names


def test_bearish_option_signal_requires_genuinely_bearish_trend():
    bearish = StrategyRegistry().generate_signals(
        make_context(
            trend_score=35,
            chart_score=50,
            patterns=["below_vwap"],
            relative_volume=1.8,
        )
    )
    bullish = StrategyRegistry().generate_signals(
        make_context(
            trend_score=75,
            chart_score=75,
            patterns=["below_vwap"],
            relative_volume=1.8,
        )
    )

    bearish_signal = next(signal for signal in bearish if signal.strategy == "bearish-options-momentum")
    assert bearish_signal.direction == SignalDirection.LONG_PUT
    assert bearish_signal.stop_price > bearish_signal.target_price
    assert all(signal.strategy != "bearish-options-momentum" for signal in bullish)


def test_gap_strategies_are_not_emitted_without_true_gap_context():
    names = signal_names(
        make_context(
            trend_score=85,
            chart_score=80,
            patterns=["breakout_pressure", "vwap_reclaim_or_hold"],
            relative_volume=2.5,
        )
    )

    assert "gap-continuation" not in names
    assert "gap-fade" not in names
