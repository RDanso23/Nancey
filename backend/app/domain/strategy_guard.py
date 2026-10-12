from collections import defaultdict
from math import comb
from zoneinfo import ZoneInfo

from app.domain.enums import JournalDecision


class StrategyPerformanceGuard:
    """Exact session sign test with multiplicity and repeated-test alpha spending.

    Only completed, real-feed paper trades count. Evaluate at weekly checkpoints;
    automatic action can only disable entries, never expand risk or promote code.
    """

    def __init__(self, settings, disabled=None, evaluations=0):
        self.settings = settings
        self.disabled = dict(disabled or {})
        self.evaluations = evaluations
        self.results = []

    def evaluate(self, journal):
        from app.domain.performance import completed_trade_ledger

        eligible = [
            entry
            for entry in journal
            if entry.decision == JournalDecision.EXITED
            and entry.scanner_context.get("data_source") == "alpaca"
            and entry.scanner_context.get("mode") == "paper"
        ]
        ledger = completed_trade_ledger(eligible)
        by_strategy = defaultdict(list)
        for trade in ledger:
            by_strategy[trade.setup_type].append(trade)
        self.evaluations += 1
        # Sum of 1/(k*(k+1)) over all evaluations is one.
        threshold = self.settings.nancy_strategy_disable_alpha / (
            self.evaluations * (self.evaluations + 1) * max(1, len(by_strategy))
        )
        self.results = []
        for strategy, trades in by_strategy.items():
            daily = defaultdict(float)
            for trade in trades:
                daily[
                    trade.opened_at.astimezone(ZoneInfo("America/New_York")).date().isoformat()
                ] += trade.net_pnl
            observations = [pnl for pnl in daily.values() if abs(pnl) > 0.01]
            losses = sum(pnl < 0 for pnl in observations)
            n = len(observations)
            p_value = sum(comb(n, k) for k in range(losses, n + 1)) / (2**n) if n else 1.0
            sufficient = (
                len(trades) >= self.settings.nancy_strategy_disable_min_trades
                and n >= self.settings.nancy_strategy_disable_min_sessions
            )
            net = sum(trade.net_pnl for trade in trades)
            disable = sufficient and net < 0 and p_value <= threshold
            result = {
                "strategy": strategy,
                "trades": len(trades),
                "sessions": n,
                "losing_sessions": losses,
                "net_pnl": round(net, 2),
                "p_value": p_value,
                "threshold": threshold,
                "sufficient_sample": sufficient,
                "disable": disable,
            }
            self.results.append(result)
            if disable:
                self.disabled[strategy] = result
        return self.results
