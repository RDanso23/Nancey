"""One cash-flow ledger for monthly metrics and account reconciliation."""

from collections import defaultdict
from datetime import datetime


def monthly_metrics(broker, journal, curve):
    active, ledger = {}, []
    for fill in broker.fills:
        symbol = fill["symbol"]
        row = active.setdefault(symbol, {"symbol": symbol, "quantity": 0., "entry_quantity": 0., "cashflow": 0., "fees": 0., "slippage": 0., "opened_at": fill["timestamp"]})
        buy = fill["side"] == "buy"
        if buy:
            row["entry_quantity"] += fill["qty"]
        row["quantity"] += fill["qty"] * (1 if buy else -1)
        row["cashflow"] += fill["qty"] * fill["price"] * (-1 if buy else 1) - fill["fees"]
        row["fees"] += fill["fees"]
        row["slippage"] += fill["slippage"]
        if abs(row["quantity"]) < 1e-6:
            opened = datetime.fromisoformat(row["opened_at"])
            candidates = [e for e in journal if e.ticker == symbol and e.timestamp <= opened and e.actual_fill]
            entry = max(candidates, key=lambda e: e.timestamp) if candidates else None
            ledger.append({**row, "quantity": row["entry_quantity"], "remaining_qty": 0, "net_pnl": row["cashflow"], "gross_pnl": row["cashflow"] + row["fees"], "closed_at": fill["timestamp"], "duration_seconds": (datetime.fromisoformat(fill["timestamp"]) - opened).total_seconds(), "strategy": entry.setup_type if entry else "unattributed", "high_conviction": bool(entry and entry.high_conviction), "entry_reasons": entry.approval_reasons if entry else [], "exit": entry.exit if entry else {}, "regime": entry.scanner_context.get("trend_regime", "unavailable") if entry else "unavailable"})
            active.pop(symbol)
    account = broker.account
    expected_cash = broker.starting_equity + sum(f["qty"] * f["price"] * (-1 if f["side"] == "buy" else 1) - f["fees"] for f in broker.fills)
    expected_equity = expected_cash + sum(p.qty * p.market_price for p in broker.positions.values())
    closed_net = sum(t["net_pnl"] for t in ledger)
    errors = []
    if abs(expected_cash - account.cash) > .01:
        errors.append("Fill cash flow does not reconcile with account cash")
    if abs(expected_equity - account.equity) > .011:
        errors.append("Cash plus marked positions does not reconcile with equity")
    if abs(account.realized_pnl + account.unrealized_pnl - (account.equity - broker.starting_equity)) > .011:
        errors.append("Realized plus unrealized P/L does not reconcile")
    book = broker.book()
    if set(book) != set(broker.positions) or any(abs(book[s]["qty"] - broker.positions[s].qty) > 1e-6 for s in book if s in broker.positions):
        errors.append("Position quantities differ from canonical fill ledger")
    if not active and abs(closed_net - (account.equity - broker.starting_equity)) > .011:
        errors.append("Completed trades do not reconcile with net account P/L")
    pnls = [t["net_pnl"] for t in ledger]
    wins, losses = [p for p in pnls if p > 0], [p for p in pnls if p < 0]
    gross_win, gross_loss = sum(wins), -sum(losses)
    expectancy = sum(pnls) / len(pnls) if pnls else None
    average_win = sum(wins) / len(wins) if wins else None
    average_loss = sum(losses) / len(losses) if losses else None
    if pnls:
        weighted = (len(wins) * (average_win or 0) + len(losses) * (average_loss or 0)) / len(pnls)
        if abs(weighted - expectancy) > 1e-6:
            errors.append("Expectancy does not reconcile with winner/loser averages")
    by_symbol, by_strategy, by_regime = defaultdict(float), defaultdict(float), defaultdict(float)
    streak = longest = 0
    for t in ledger:
        by_symbol[t["symbol"]] += t["net_pnl"]
        by_strategy[t["strategy"]] += t["net_pnl"]
        by_regime[t["regime"]] += t["net_pnl"]
        streak = streak + 1 if t["net_pnl"] < 0 else 0
        longest = max(longest, streak)
    daily = {}
    for point in curve:
        daily[point["date"]] = point["equity"]
    prior, daily_pnl, weekly = broker.starting_equity, {}, defaultdict(float)
    for day, equity in sorted(daily.items()):
        daily_pnl[day] = equity - prior
        stamp = datetime.fromisoformat(day).isocalendar()
        weekly[f"{stamp.year}-W{stamp.week:02}"] += equity - prior
        prior = equity
    return {"starting_balance": broker.starting_equity, "ending_balance": account.equity, "net_pnl": round(account.equity - broker.starting_equity, 2), "return_pct": (account.equity - broker.starting_equity) / broker.starting_equity, "realized_pnl": account.realized_pnl, "unrealized_pnl": account.unrealized_pnl, "total_trades": len(ledger), "winning_trades": len(wins), "losing_trades": len(losses), "win_rate": len(wins) / len(pnls) if pnls else None, "average_winner": average_win, "average_loser": average_loss, "expectancy": expectancy, "profit_factor": gross_win / gross_loss if gross_loss else None, "profit_factor_note": "Undefined without any losing trades" if not gross_loss else None, "maximum_drawdown": account.max_drawdown, "maximum_consecutive_losses": longest, "average_holding_seconds": sum(t["duration_seconds"] for t in ledger) / len(ledger) if ledger else None, "fees": sum(f["fees"] for f in broker.fills), "slippage": sum(f["slippage"] for f in broker.fills), "completed_trade_ledger": ledger, "open_round_trips": list(active.values()), "reconciliation": {"reconciled": not errors, "errors": errors, "closed_trade_net_pnl": closed_net, "expected_cash": expected_cash, "expected_equity": expected_equity, "tolerance": .01}, "performance_by_symbol": dict(by_symbol), "performance_by_strategy": dict(by_strategy), "performance_by_regime": dict(by_regime), "daily_pnl": daily_pnl, "weekly_pnl": dict(weekly), "best_day": max(daily_pnl, key=daily_pnl.get) if daily_pnl else None, "worst_day": min(daily_pnl, key=daily_pnl.get) if daily_pnl else None, "best_strategy": max(by_strategy, key=by_strategy.get) if by_strategy else None, "worst_strategy": min(by_strategy, key=by_strategy.get) if by_strategy else None, "sample_warning": "Insufficient sample for profitability validation" if len(ledger) < 100 else "One month is not official out-of-sample validation", "official_validation": "NOT_OFFICIAL: frozen current-strategy historical research, not blind holdout"}
