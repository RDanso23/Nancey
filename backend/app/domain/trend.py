from itertools import pairwise
from statistics import mean

from app.domain.schemas import Bar, TrendScore


class TrendIntelligenceEngine:
    def score(self, symbol: str, bars_by_timeframe: dict[str, list[Bar]]) -> TrendScore:
        timeframe_scores: dict[str, int] = {}
        for timeframe, bars in bars_by_timeframe.items():
            timeframe_scores[timeframe] = self._score_bars(bars)

        aggregate = int(mean(timeframe_scores.values())) if timeframe_scores else 0
        relative_strength = round((aggregate - 50) / 50, 3)
        regime_note = "bullish" if aggregate >= 65 else "bearish" if aggregate <= 40 else "mixed"
        return TrendScore(
            symbol=symbol,
            score=max(0, min(100, aggregate)),
            timeframe_scores=timeframe_scores,
            relative_strength=relative_strength,
            regime_note=regime_note,
        )

    def _score_bars(self, bars: list[Bar]) -> int:
        if len(bars) < 3:
            return 50
        closes = [bar.close for bar in bars]
        volumes = [bar.volume for bar in bars]
        slope = (closes[-1] - closes[0]) / closes[0] if closes[0] else 0
        higher_highs = sum(1 for prev, cur in pairwise(bars) if cur.high > prev.high)
        higher_lows = sum(1 for prev, cur in pairwise(bars) if cur.low > prev.low)
        volume_expansion = volumes[-1] / mean(volumes[:-1]) if len(volumes) > 1 and mean(volumes[:-1]) else 1

        score = 50 + int(slope * 250) + higher_highs * 3 + higher_lows * 3
        if closes[-1] > mean(closes):
            score += 8
        if volume_expansion > 1.5 and slope > 0:
            score += 8
        if volume_expansion > 1.5 and slope < 0:
            score -= 8
        return max(0, min(100, score))
