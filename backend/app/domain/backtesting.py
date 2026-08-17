from app.domain.schemas import BacktestResult, Bar


class Backtester:
    def run_momentum_sample(self, bars: list[Bar], strategy: str = "momentum") -> BacktestResult:
        if len(bars) < 5:
            return BacktestResult(
                strategy=strategy,
                trades=0,
                pnl=0,
                win_rate=0,
                expectancy=0,
                profit_factor=0,
                max_drawdown=0,
                sharpe=0,
                sortino=0,
                includes_losers=False,
            )

        trade_pnls: list[float] = []
        for idx in range(1, len(bars) - 1):
            prev = bars[idx - 1]
            cur = bars[idx]
            nxt = bars[idx + 1]
            if cur.close > prev.close and cur.volume > prev.volume:
                entry = cur.close
                stop = entry * 0.97
                target = entry * 1.06
                exit_price = min(max(nxt.close, stop), target)
                trade_pnls.append(exit_price - entry)

        wins = [pnl for pnl in trade_pnls if pnl > 0]
        losses = [pnl for pnl in trade_pnls if pnl <= 0]
        pnl = sum(trade_pnls)
        win_rate = len(wins) / len(trade_pnls) if trade_pnls else 0
        avg_win = sum(wins) / len(wins) if wins else 0
        avg_loss = abs(sum(losses) / len(losses)) if losses else 0
        expectancy = win_rate * avg_win - (1 - win_rate) * avg_loss
        profit_factor = sum(wins) / abs(sum(losses)) if losses and sum(losses) else float(len(wins))
        max_drawdown = self._max_drawdown(trade_pnls)
        return BacktestResult(
            strategy=strategy,
            trades=len(trade_pnls),
            pnl=round(pnl, 2),
            win_rate=round(win_rate, 3),
            expectancy=round(expectancy, 4),
            profit_factor=round(profit_factor, 3),
            max_drawdown=round(max_drawdown, 4),
            sharpe=0.0,
            sortino=0.0,
            includes_losers=bool(losses),
        )

    def _max_drawdown(self, pnls: list[float]) -> float:
        equity = 0.0
        peak = 0.0
        drawdown = 0.0
        for pnl in pnls:
            equity += pnl
            peak = max(peak, equity)
            drawdown = min(drawdown, equity - peak)
        return abs(drawdown)
