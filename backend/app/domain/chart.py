from statistics import mean

from app.domain.schemas import Bar, ChartSignal


class ChartIntelligenceEngine:
    def analyze(self, symbol: str, bars: list[Bar]) -> ChartSignal:
        if len(bars) < 5:
            return ChartSignal(symbol=symbol, confirmation="INSUFFICIENT_DATA", patterns=[], score=40)

        highs = [bar.high for bar in bars]
        lows = [bar.low for bar in bars]
        closes = [bar.close for bar in bars]
        volumes = [bar.volume for bar in bars]
        support = min(lows[-10:])
        resistance = max(highs[-10:])
        typical_price_volume = [((b.high + b.low + b.close) / 3) * b.volume for b in bars]
        total_volume = sum(volumes)
        vwap = sum(typical_price_volume) / total_volume if total_volume else closes[-1]

        patterns: list[str] = []
        score = 50
        if closes[-1] >= resistance * 0.997 and volumes[-1] > mean(volumes[:-1]) * 1.25:
            patterns.append("breakout_pressure")
            score += 18
        if closes[-1] > vwap:
            patterns.append("vwap_reclaim_or_hold")
            score += 12
        else:
            patterns.append("below_vwap")
            score -= 8
        if lows[-1] > lows[-2] and highs[-1] > highs[-2]:
            patterns.append("higher_high_higher_low")
            score += 10
        if closes[-1] < support * 1.003:
            patterns.append("support_test")
            score -= 4

        confirmation = "STRONG" if score >= 80 else "PASS" if score >= 65 else "WEAK"
        return ChartSignal(
            symbol=symbol,
            confirmation=confirmation,
            patterns=patterns,
            support=round(support, 2),
            resistance=round(resistance, 2),
            vwap=round(vwap, 2),
            score=max(0, min(100, score)),
        )
