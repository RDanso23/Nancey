from datetime import UTC, datetime

from app.domain.enums import JournalDecision
from app.domain.performance import completed_trade_ledger, reconcile_completed_trade_ledger
from app.domain.schemas import TradeJournalEntry


def test_subcent_fill_precision_does_not_accumulate_false_reconciliation_drift():
    journal = []
    trade_count = 417
    raw_profit_per_trade = 0.000049
    opened_at = datetime(2026, 1, 2, 14, 30, tzinfo=UTC)

    for index in range(trade_count):
        journal.append(
            TradeJournalEntry(
                ticker="SPY",
                side="long",
                setup_type="precision-test",
                decision=JournalDecision.EXITED,
                timestamp=opened_at,
                actual_fill={
                    "side": "buy",
                    "filled_qty": 1.0,
                    "filled_avg_price": 100.0,
                },
                exit={
                    "timestamp": opened_at.isoformat(),
                    "order": {
                        "side": "sell",
                        "filled_qty": 1.0,
                        "filled_avg_price": 100.0 + raw_profit_per_trade,
                    },
                },
                quantity=1.0,
            )
        )

    ledger = completed_trade_ledger(journal)
    raw_total = trade_count * raw_profit_per_trade
    reconciliation = reconcile_completed_trade_ledger(
        ledger,
        starting_equity=2000.0,
        ending_equity=2000.0 + raw_total,
    )

    assert ledger[0].net_pnl == raw_profit_per_trade
    assert reconciliation.reported_net_pnl == 0.02
    assert reconciliation.ledger_net_pnl == 0.02
    assert reconciliation.reconciliation_error == 0.0
    assert reconciliation.reconciled is True
