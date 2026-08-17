from datetime import datetime

from app.domain.enums import JournalDecision
from app.domain.schemas import (
    CompletedTradeLedgerEntry,
    OpportunityAccounting,
    PerformanceReconciliation,
    TradeJournalEntry,
)

ROUNDING_TOLERANCE = 0.01


def completed_trade_ledger(journal: list[TradeJournalEntry]) -> list[CompletedTradeLedgerEntry]:
    ledger: list[CompletedTradeLedgerEntry] = []
    for entry in sorted(journal, key=lambda item: item.timestamp):
        if entry.decision != JournalDecision.EXITED:
            continue
        fees = round(_fees(entry), 4)
        slippage = round(_slippage(entry), 4)
        # Preserve fill-level precision across the ledger. Rounding every trade before
        # aggregation can accumulate pennies of artificial reconciliation error over
        # hundreds of trades even when broker cash accounting is exact.
        net_pnl = _fill_based_net_pnl(entry)
        ledger.append(
            CompletedTradeLedgerEntry(
                journal_id=entry.id,
                session_id=entry.session_id,
                ticker=entry.ticker,
                side=entry.side,
                setup_type=entry.setup_type,
                opened_at=entry.timestamp,
                closed_at=_closed_at(entry),
                quantity=entry.quantity,
                gross_pnl=net_pnl + fees,
                fees=fees,
                net_pnl=net_pnl,
                slippage=slippage,
                high_conviction=entry.high_conviction,
                holding_time_seconds=entry.holding_time_seconds,
            )
        )
    return ledger


def opportunity_accounting(journal: list[TradeJournalEntry]) -> OpportunityAccounting:
    composites: dict[tuple[str | None, str, str], dict[str, object]] = {}
    for entry in journal:
        key = _composite_key(entry)
        bucket = composites.setdefault(
            key,
            {
                "raw": 0,
                "suppressed": 0,
                "rejected": False,
                "approved": False,
                "executed": False,
            },
        )
        raw_signals = entry.scanner_context.get("raw_strategy_signals", [])
        raw_count = len(raw_signals) if isinstance(raw_signals, list) and raw_signals else 1
        families = {
            str(signal.get("family"))
            for signal in raw_signals
            if isinstance(signal, dict) and signal.get("family")
        }
        suppressed = max(0, raw_count - len(families)) if families else 0
        bucket["raw"] = max(int(bucket["raw"]), raw_count)
        bucket["suppressed"] = max(int(bucket["suppressed"]), suppressed)
        if entry.decision == JournalDecision.REJECTED:
            bucket["rejected"] = True
        if entry.decision in {
            JournalDecision.APPROVED,
            JournalDecision.ENTERED,
            JournalDecision.MANAGED,
            JournalDecision.EXITED,
        }:
            bucket["approved"] = True
        if entry.decision == JournalDecision.EXITED:
            bucket["executed"] = True

    executed = sum(1 for item in composites.values() if item["executed"])
    approved = sum(1 for item in composites.values() if item["approved"])
    rejected = sum(1 for item in composites.values() if item["rejected"] and not item["approved"])
    return OpportunityAccounting(
        raw_strategy_detections=sum(int(item["raw"]) for item in composites.values()),
        duplicate_correlated_signals_suppressed=sum(
            int(item["suppressed"]) for item in composites.values()
        ),
        composite_opportunities_created=len(composites),
        composite_opportunities_evaluated=len(composites),
        composite_opportunities_rejected=rejected,
        approved_opportunities=approved,
        executed_trades=executed,
    )


def reconcile_completed_trade_ledger(
    ledger: list[CompletedTradeLedgerEntry],
    *,
    starting_equity: float,
    ending_equity: float,
    unrealized_pnl: float = 0.0,
    tolerance: float = ROUNDING_TOLERANCE,
) -> PerformanceReconciliation:
    realized = round(sum(item.net_pnl for item in ledger), 2)
    fees = round(sum(item.fees for item in ledger), 4)
    slippage = round(sum(item.slippage for item in ledger), 4)
    reported_net = round(ending_equity - starting_equity - unrealized_pnl, 2)
    error = round(realized - reported_net, 2)
    return PerformanceReconciliation(
        starting_equity=round(starting_equity, 2),
        ending_equity=round(ending_equity, 2),
        realized_pnl=realized,
        unrealized_pnl=round(unrealized_pnl, 2),
        fees=fees,
        slippage=slippage,
        ledger_net_pnl=realized,
        reported_net_pnl=reported_net,
        reconciliation_error=error,
        reconciled=abs(error) <= tolerance,
    )


def assert_reconciled(reconciliation: PerformanceReconciliation) -> None:
    if not reconciliation.reconciled:
        raise ValueError(
            "Completed-trade ledger does not reconcile: "
            f"ledger={reconciliation.ledger_net_pnl}, "
            f"reported={reconciliation.reported_net_pnl}, "
            f"error={reconciliation.reconciliation_error}"
        )


def _fill_based_net_pnl(entry: TradeJournalEntry) -> float:
    """Reconstruct closed-trade P/L from actual fills instead of rounded journal totals.

    This keeps partial exits and pyramids internally consistent with broker cash accounting.
    If the fill history is incomplete or does not net to a closed position, fail safely back
    to the journal's realized P/L rather than inventing a result.
    """
    orders: list[dict] = []
    if isinstance(entry.actual_fill, dict) and entry.actual_fill:
        orders.append(entry.actual_fill)
    orders.extend(
        order
        for action in entry.management_actions
        if (order := _action_order(action))
    )
    exit_order = _exit_order(entry)
    if exit_order:
        orders.append(exit_order)

    cashflow = 0.0
    net_qty = 0.0
    buy_seen = False
    sell_seen = False
    usable_fills = 0
    for order in orders:
        qty = _order_value(order, "filled_qty")
        price = _order_value(order, "filled_avg_price")
        if qty <= 0 or price <= 0:
            continue
        side = str(order.get("side") or "").lower()
        fees = _order_value(order, "fees")
        if "buy" in side:
            cashflow -= qty * price
            net_qty += qty
            buy_seen = True
        elif "sell" in side:
            cashflow += qty * price
            net_qty -= qty
            sell_seen = True
        else:
            continue
        cashflow -= fees
        usable_fills += 1

    if usable_fills >= 2 and buy_seen and sell_seen and abs(net_qty) <= 1e-4:
        return cashflow
    return float(entry.realized_pnl or 0.0)


def _composite_key(entry: TradeJournalEntry) -> tuple[str | None, str, str]:
    day = entry.timestamp.date().isoformat()
    return entry.session_id, day, entry.ticker


def _closed_at(entry: TradeJournalEntry) -> datetime:
    timestamp = entry.exit.get("timestamp") if isinstance(entry.exit, dict) else None
    if isinstance(timestamp, str):
        return datetime.fromisoformat(timestamp)
    if isinstance(timestamp, datetime):
        return timestamp
    return entry.timestamp


def _fees(entry: TradeJournalEntry) -> float:
    return (
        _order_value(entry.actual_fill, "fees")
        + sum(_order_value(_action_order(action), "fees") for action in entry.management_actions)
        + _order_value(_exit_order(entry), "fees")
    )


def _slippage(entry: TradeJournalEntry) -> float:
    return (
        float(entry.slippage or 0.0)
        + sum(
            _order_value(_action_order(action), "slippage")
            for action in entry.management_actions
        )
        + _order_value(_exit_order(entry), "slippage")
    )


def _action_order(action: dict) -> dict:
    order = action.get("order") if isinstance(action, dict) else None
    return order if isinstance(order, dict) else {}


def _exit_order(entry: TradeJournalEntry) -> dict:
    order = entry.exit.get("order") if isinstance(entry.exit, dict) else None
    return order if isinstance(order, dict) else {}


def _order_value(order: dict, key: str) -> float:
    value = order.get(key) if isinstance(order, dict) else None
    return float(value or 0.0)
