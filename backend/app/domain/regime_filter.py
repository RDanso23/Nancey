from dataclasses import dataclass

from app.domain.enums import SignalDirection
from app.domain.schemas import Bar

BULLISH_DIRECTIONS = {
    SignalDirection.LONG,
    SignalDirection.LONG_CALL,
    SignalDirection.DEBIT_CALL_SPREAD,
}

# These are point-in-time entry gates, not end-of-day regime labels. They are
# deliberately stricter than the earlier version because validated SIP replay
# showed that low-activity and non-bullish conditions dominated losses.
MIN_INDEX_SCORE = 52
MIN_AVERAGE_MARKET_SCORE = 60
MIN_ACTIVE_RANGE_PCT = 0.006
LOW_ACTIVITY_EXCEPTION_SCORE = 95
LOW_ACTIVITY_EXCEPTION_RELATIVE_VOLUME = 1.75


@dataclass(slots=True)
class EntryRegimeAssessment:
    allowed: bool
    label: str
    reason: str
    market_score: int
    recent_range_pct: float
    size_multiplier: float = 1.0

    def as_dict(self) -> dict[str, object]:
        return {
            "allowed": self.allowed,
            "label": self.label,
            "reason": self.reason,
            "market_score": self.market_score,
            "recent_range_pct": round(self.recent_range_pct, 6),
            "size_multiplier": self.size_multiplier,
        }


def _trend_score(bars: list[Bar]) -> int:
    if len(bars) < 10:
        return 50
    closes = [bar.close for bar in bars]
    first = closes[0]
    last = closes[-1]
    fast = sum(closes[-5:]) / min(5, len(closes))
    slow_window = closes[-20:]
    slow = sum(slow_window) / len(slow_window)
    session_return = (last / first - 1.0) if first > 0 else 0.0
    score = 50.0
    score += max(-20.0, min(20.0, session_return / 0.005 * 20.0))
    slow_gap = (last / slow - 1.0) if slow > 0 else 0.0
    score += max(-15.0, min(15.0, slow_gap / 0.003 * 15.0))
    score += 10.0 if fast > slow else -10.0 if fast < slow else 0.0
    return max(0, min(100, round(score)))


def _range_pct(bars: list[Bar]) -> float:
    window = bars[-20:]
    if len(window) < 3 or window[0].close <= 0:
        return 0.0
    return (
        max(bar.high for bar in window) - min(bar.low for bar in window)
    ) / window[0].close


async def assess_entry_regime(
    market_data,
    *,
    direction: SignalDirection,
    opportunity_score: int,
    relative_volume: float,
) -> EntryRegimeAssessment:
    if (
        getattr(market_data, "historical_data_source", None)
        == "basic_demo_historical"
    ):
        return EntryRegimeAssessment(
            True,
            "demo-pipeline",
            "Demo replay bypasses the real-market regime gate",
            50,
            0.0,
            1.0,
        )
    if direction not in BULLISH_DIRECTIONS:
        return EntryRegimeAssessment(
            True,
            "non-long",
            "Broad-market long gate not applicable",
            50,
            0.0,
            0.75,
        )

    spy = await market_data.get_bars("SPY", limit=120)
    qqq = await market_data.get_bars("QQQ", limit=120)
    if len(spy) < 10 or len(qqq) < 10:
        return EntryRegimeAssessment(
            False,
            "insufficient",
            "Insufficient point-in-time SPY/QQQ bars for market regime confirmation",
            0,
            0.0,
            0.0,
        )

    spy_score = _trend_score(spy)
    qqq_score = _trend_score(qqq)
    market_score = round((spy_score + qqq_score) / 2)
    recent_range = max(_range_pct(spy), _range_pct(qqq))

    # Do not let one strong index hide material weakness in the other.
    if min(spy_score, qqq_score) < MIN_INDEX_SCORE:
        return EntryRegimeAssessment(
            False,
            "index-divergence-or-bearish",
            (
                "Both SPY and QQQ must be supportive for a new long entry "
                f"(SPY {spy_score}, QQQ {qqq_score})"
            ),
            market_score,
            recent_range,
            0.0,
        )

    if market_score < MIN_AVERAGE_MARKET_SCORE:
        return EntryRegimeAssessment(
            False,
            "non-supportive",
            (
                f"Broad-market score {market_score} is below the "
                f"{MIN_AVERAGE_MARKET_SCORE} long-entry floor"
            ),
            market_score,
            recent_range,
            0.0,
        )

    low_activity_exception = (
        opportunity_score >= LOW_ACTIVITY_EXCEPTION_SCORE
        and relative_volume >= LOW_ACTIVITY_EXCEPTION_RELATIVE_VOLUME
    )
    if recent_range < MIN_ACTIVE_RANGE_PCT and not low_activity_exception:
        return EntryRegimeAssessment(
            False,
            "low-activity",
            (
                f"Broad-market visible range {recent_range:.2%} is below "
                f"{MIN_ACTIVE_RANGE_PCT:.2%}; only a >= {LOW_ACTIVITY_EXCEPTION_SCORE} "
                "score with >=1.75x relative volume may override"
            ),
            market_score,
            recent_range,
            0.0,
        )

    size_multiplier = 1.0
    label = "supportive"
    if market_score < 68:
        size_multiplier = min(size_multiplier, 0.75)
        label = "moderately-supportive"
    if recent_range < MIN_ACTIVE_RANGE_PCT and low_activity_exception:
        size_multiplier = min(size_multiplier, 0.50)
        label = "exceptional-low-activity"
    if recent_range > 0.02:
        size_multiplier = min(size_multiplier, 0.65)
        label = "high-volatility"

    return EntryRegimeAssessment(
        True,
        label,
        "Point-in-time SPY/QQQ trend and activity permit a long entry",
        market_score,
        recent_range,
        size_multiplier,
    )


def adaptive_stop_distance_pct(
    bars: list[Bar],
    entry_price: float,
    *,
    high_conviction: bool = False,
) -> float:
    if entry_price <= 0 or len(bars) < 3:
        return 0.02 if high_conviction else 0.025
    true_ranges: list[float] = []
    previous_close = bars[0].close
    for bar in bars[1:]:
        true_ranges.append(
            max(
                bar.high - bar.low,
                abs(bar.high - previous_close),
                abs(bar.low - previous_close),
            )
        )
        previous_close = bar.close
    sample = true_ranges[-14:]
    atr = sum(sample) / max(1, len(sample))
    raw = (atr / entry_price) * (1.5 if high_conviction else 1.8)
    minimum = 0.006 if high_conviction else 0.008
    maximum = 0.020 if high_conviction else 0.025
    return round(max(minimum, min(maximum, raw)), 6)
