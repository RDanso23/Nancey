import asyncio
import json
from datetime import date

from app.config import Settings
from app.domain.schemas import ValidationRunRequest
from app.persistence.journal import JournalRepository
from app.services.alpha_validation import AlphaBlindValidationEngine


async def main() -> None:
    engine = AlphaBlindValidationEngine(
        Settings(nancy_paper_slippage_bps=8),
        JournalRepository(),
    )
    result = await engine.run_blind_historical(
        ValidationRunRequest(
            start_date=date(2026, 8, 17),
            end_date=date(2026, 8, 21),
            starting_balance=2000,
            official=False,
            tick_minutes=15,
            label="August 17-21 2026 Nancy Turbo weekly replay",
        )
    )
    metrics = result.metrics
    payload = {
        "status": result.status.value,
        "start_date": result.start_date.isoformat(),
        "end_date": result.end_date.isoformat(),
        "sessions": len(result.daily_results),
        "starting_balance": metrics.starting_balance,
        "ending_balance": metrics.ending_balance,
        "net_pnl": metrics.net_pnl,
        "return_pct": metrics.return_pct,
        "total_trades": metrics.total_trades,
        "winning_trades": metrics.winning_trades,
        "losing_trades": metrics.losing_trades,
        "win_rate": metrics.win_rate,
        "expectancy_per_trade": metrics.expectancy_per_trade,
        "profit_factor": metrics.profit_factor,
        "maximum_drawdown": metrics.maximum_drawdown,
        "maximum_drawdown_pct": metrics.maximum_drawdown_pct,
        "rejected_opportunities": metrics.rejected_opportunities,
        "strategy_pnl": metrics.performance_by_strategy,
        "regime_pnl": metrics.performance_by_market_regime,
        "metrics_reconciled": result.data_quality.metrics_reconciled,
        "reconciliation_error": result.data_quality.reconciliation_error,
        "real_historical_data": result.data_quality.real_historical_data,
        "failure_reasons": result.failure_reasons,
        "alpha_status": engine.last_alpha_status,
        "daily_results": [item.model_dump(mode="json") for item in result.daily_results],
    }
    print("NANCY_AUG17_21_2026_REPLAY=" + json.dumps(payload, sort_keys=True))


if __name__ == "__main__":
    asyncio.run(main())
