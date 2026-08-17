from itertools import pairwise
from statistics import mean

from app.domain.schemas import Bar, TrendScore


class TrendIntelligenceEngine:
    def score(
        self,
        symbol: str,
        bars_by_timeframe: dict[str, list[Bar]],
        benchmark_by_timeframe: dict[str, list[Bar]] | None = None,
    ) -> TrendScore:
        timeframe_scores: dict[str, int] = {}
        for timeframe, bars in bars_by_timeframe.items():
            timeframe_scores[timeframe] = self._score_bars(bars)

        aggregate = int(mean(timeframe_scores.values())) if timeframe_scores else 50
        relative_strength = self._relative_strength(
            bars_by_timeframe, benchmark_by_timeframe or {}
        )
        regime_note = (
            "bullish" if aggregate >= 65 else "bearish" if aggregate <= 40 else "mixed"
        )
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
        comparisons = max(1, len(bars) - 1)
        slope = (closes[-1] / closes[0] - 1.0) if closes[0] else 0.0
        slope_component = max(-20.0, min(20.0, slope / 0.03 * 20.0))

        higher_high_ratio = (
            sum(1 for prev, cur in pairwise(bars) if cur.high > prev.high) / comparisons
        )
        higher_low_ratio = (
            sum(1 for prev, cur in pairwise(bars) if cur.low > prev.low) / comparisons
        )
        structure_component = (
            (higher_high_ratio + higher_low_ratio) / 2.0 - 0.5
        ) * 30.0

        up_ratio = sum(1 for prev, cur in pairwise(closes) if cur > prev) / comparisons
        consistency_component = (up_ratio - 0.5) * 20.0
        mean_close = mean(closes)
        location_component = (
            6.0 if closes[-1] > mean_close else -6.0 if closes[-1] < mean_close else 0.0
        )

        previous_volume = mean(volumes[:-1]) if len(volumes) > 1 and volumes[:-1] else 0.0
        volume_expansion = volumes[-1] / previous_volume if previous_volume else 1.0
        volume_component = 0.0
        if volume_expansion > 1.5:
            volume_component = 6.0 if slope > 0 else -6.0 if slope < 0 else 0.0

        score = (
            50.0
            + slope_component
            + structure_component
            + consistency_component
            + location_component
            + volume_component
        )
        return max(0, min(100, round(score)))

    def _relative_strength(
        self,
        bars_by_timeframe: dict[str, list[Bar]],
        benchmark_by_timeframe: dict[str, list[Bar]],
    ) -> float:
        if not benchmark_by_timeframe:
            return 0.0
        for timeframe in ("15m", "5m", "1m", "1h"):
            bars = bars_by_timeframe.get(timeframe) or []
            benchmark = benchmark_by_timeframe.get(timeframe) or []
            if len(bars) < 2 or len(benchmark) < 2:
                continue
            own_start = bars[0].close
            benchmark_start = benchmark[0].close
            if own_start <= 0 or benchmark_start <= 0:
                continue
            own_return = bars[-1].close / own_start - 1.0
            benchmark_return = benchmark[-1].close / benchmark_start - 1.0
            excess_return = own_return - benchmark_return
            return round(max(-1.0, min(1.0, excess_return / 0.02)), 3)
        return 0.0
