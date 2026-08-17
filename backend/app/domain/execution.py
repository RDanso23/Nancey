from app.domain.enums import ExecutionDecision, OrderType
from app.domain.schemas import ExecutionPlan, Quote


class ExecutionIntelligenceEngine:
    def plan_entry(self, quote: Quote, urgency: int) -> ExecutionPlan:
        spread_pct = quote.spread_pct
        if quote.last <= 0 or quote.volume <= 0:
            return ExecutionPlan(
                decision=ExecutionDecision.REJECT,
                order_type=None,
                limit_price=None,
                reason="Invalid or illiquid quote",
                expected_slippage_pct=1.0,
            )
        if spread_pct > 0.015:
            return ExecutionPlan(
                decision=ExecutionDecision.WAIT,
                order_type=None,
                limit_price=None,
                reason="Spread too wide for safe entry",
                expected_slippage_pct=spread_pct,
            )
        if urgency >= 85 and spread_pct <= 0.005:
            limit_price = round(min(quote.ask, quote.last * 1.002), 2)
            return ExecutionPlan(
                decision=ExecutionDecision.MARKETABLE_LIMIT,
                order_type=OrderType.MARKETABLE_LIMIT,
                limit_price=limit_price,
                reason="Tight spread and high urgency",
                expected_slippage_pct=spread_pct,
            )
        limit_price = round((quote.bid + quote.ask) / 2, 2)
        return ExecutionPlan(
            decision=ExecutionDecision.LIMIT,
            order_type=OrderType.LIMIT,
            limit_price=limit_price,
            reason="Default limit entry for execution quality",
            expected_slippage_pct=spread_pct / 2,
        )
