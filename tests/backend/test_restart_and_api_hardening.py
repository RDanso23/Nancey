from datetime import UTC, datetime, timedelta

from app.adapters.broker.paper import PaperBroker
from app.config import Settings


def test_paper_broker_snapshot_restores_period_anchors_and_cash():
    now = [datetime(2026, 8, 17, 14, tzinfo=UTC)]
    broker = PaperBroker(starting_equity=2000, now_provider=lambda: now[0])
    broker.account.cash = 2100
    # Establish +$100 day/week/month P&L before snapshot.
    account = __import__("asyncio").run(broker.get_account())
    assert account.day_pnl == 100
    state = broker.snapshot_state()

    restored = PaperBroker(starting_equity=2000, now_provider=lambda: now[0])
    restored.restore_state(state)
    account = __import__("asyncio").run(restored.get_account())
    assert account.cash == 2100
    assert account.day_pnl == 100
    assert account.week_pnl == 100
    assert account.month_pnl == 100

    now[0] += timedelta(days=1)
    account = __import__("asyncio").run(restored.get_account())
    assert account.day_pnl == 0
    assert account.week_pnl == 100
    assert account.month_pnl == 100


def test_control_api_key_is_optional_only_in_development():
    dev = Settings(nancy_env="development", nancy_control_api_key=None)
    assert dev.nancy_control_api_key is None
    prod = Settings(nancy_env="production", nancy_control_api_key="test-control-key")
    assert prod.nancy_control_api_key is not None
