from dataclasses import dataclass

from app.domain.enums import SignalDirection
from app.domain.schemas import Bar
from app.domain.trend import TrendIntelligenceEngine

BULLISH_DIRECTIONS = {SignalDirection.LONG, SignalDirection.LONG_CALL, SignalDirection.DEBIT_CALL_SPREAD}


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


def _trend_score(symbol: str, bars: list[Bar]) -> int:
    if len(bars) < 3:
        return 50
    frames = {
        "1m": bars[-30:],
        "5m": bars[-45::5] or bars,
        "15m": bars[-60::15] or bars,
        "1h": bars[-60::30] or bars,
        "daily": bars,
        "weekly": bars,
    }
    return TrendIntelligenceEngine().score(symbol, frames).score


def _range_pct(bars: list[Bar]) -> float:
    window = bars[-20:]
    if len(window) < 3 or window[0].close <= 0:
        return 0.0
    return (max(bar.high for bar in window) - min(bar.low for bar in window)) / window[0].close


async def assess_entry_regime(
    market_data,
    *,
    direction: SignalDirection,
    opportunity_score: int,
    relative_volume: float,
) -> EntryRegimeAssessment:
    if getattr(market_data, "historical_data_source", None) == "basic_demo_historical":
        return EntryRegimeAssessment(
            True, "demo-pipeline", "Demo replay bypasses the real-market regime gate", 50, 0.0, 1.0
        )
    if direction not in BULLISH_DIRECTIONS:
        return EntryRegimeAssessment(True, "non-long", "Broad-market long gate not applicable", 50, 0.0, 0.75)

    spy = await market_data.get_bars("SPY", limit=60)
    qqq = await market_data.get_bars("QQQ", limit=60)
    if len(spy) < 10 or len(qqq) < 10:
        return EntryRegimeAssessment(False, "insufficient", "Insufficient point-in-time SPY/QQQ bars for market regime confirmation", 0, 0.0, 0.0)

    market_score = round((_trend_score("SPY", spy) + _trend_score("QQQ", qqq)) / 2)
    recent_range = max(_range_pct(spy), _range_pct(qqq))

    if market_score <= 42:
        return EntryRegimeAssessment(False, "bearish", f"Broad-market trend score {market_score} blocks new long momentum entries", market_score, recent_range, 0.0)
    if market_score < 52 and opportunity_score < 88:
        return EntryRegimeAssessment(False, "mixed-bearish", f"Mixed/bearish market score {market_score} requires Opportunity Score >= 88", market_score, recent_range, 0.0)
    if recent_range < 0.0035 and relative_volume < 1.5 and opportunity_score < 92:
        return EntryRegimeAssessment(False, "low-activity", "Low broad-market range requires >=1.5x relative volume or Turbo-quality score", market_score, recent_range, 0.0)

    size_multiplier = 1.0
    label = "supportive"
    if market_score < 60:
        size_multiplier = min(size_multiplier, 0.75)
        label = "mixed"
    if recent_range > 0.02:
        size_multiplier = min(size_multiplier, 0.65)
        label = "high-volatility"
    return EntryRegimeAssessment(True, label, "Point-in-time broad-market regime permits entry", market_score, recent_range, size_multiplier)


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
