from app.domain.schemas import DailyPlan, Opportunity


class MarketRegimeEngine:
    def classify(self, spy_trend: int, qqq_trend: int, volatility_score: int) -> str:
        avg = (spy_trend + qqq_trend) / 2
        if volatility_score >= 75:
            return "High Volatility"
        if avg >= 70:
            return "Strong Uptrend"
        if avg >= 55:
            return "Weak Uptrend"
        if avg <= 30:
            return "Strong Downtrend"
        if avg <= 45:
            return "Weak Downtrend"
        return "Sideways"


class PremarketIntelligenceEngine:
    def create_daily_plan(self, opportunities: list[Opportunity], market_regime: str) -> DailyPlan:
        sectors = ["Technology", "Energy", "Healthcare"]
        top = sorted(opportunities, key=lambda item: item.score, reverse=True)[:5]
        return DailyPlan(
            market_regime=market_regime,
            best_sectors=sectors,
            top_candidates=top,
            bullish_scenario="Break premarket highs with rising relative volume and SPY/QQQ confirmation.",
            bearish_scenario="Lose VWAP while market indices reverse or data quality degrades.",
            no_trade="Choppy price action, weak volume, unverified catalysts, or elevated Risk Meter.",
        )


class CatalystPersistenceEngine:
    def score(self, catalyst_type: str, historical_follow_through: float) -> int:
        baseline = {
            "earnings": 72,
            "guidance": 78,
            "analyst_action": 55,
            "sec_filing": 60,
            "insider_open_market_buy": 68,
            "macro": 62,
            "news": 50,
        }.get(catalyst_type, 45)
        return max(0, min(100, int(baseline * 0.7 + historical_follow_through * 30)))
