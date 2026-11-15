import asyncio
from datetime import date

import pytest
from test_replay_practice import (
    FakeReplayRepository,
    FakeScanner,
    build_engine,
    opportunity,
)

from app.domain.enums import JournalDecision, OrderSide, OrderType, ReplaySessionState
from app.domain.performance import completed_trade_ledger
from app.domain.schemas import (
    ManagedPosition,
    Order,
    Quote,
    ReplayPracticeConfig,
    TradeJournalEntry,
)


async def open_replay_position():
    repository = FakeReplayRepository()
    trader = build_engine(repository)
    await trader.start(ReplayPracticeConfig(replay_date=date(2026, 3, 9)))
    broker = trader.broker
    assert broker is not None
    clock = trader.market_data.current_time()
    broker.set_quote(Quote(symbol="AAPL", bid=100, ask=100, last=100, volume=100_000, avg_volume=100_000, timestamp=clock))
    entry_order = await broker.submit_order(
        Order(symbol="AAPL", side=OrderSide.BUY, qty=10, order_type=OrderType.MARKET)
    )
    journal = TradeJournalEntry(
        session_id=trader.status.session_id,
        ticker="AAPL", side="long", setup_type="test", decision=JournalDecision.ENTERED,
        actual_fill=entry_order.model_dump(mode="json"), quantity=10, position_value=1000,
    )
    managed = ManagedPosition(
        journal_id=journal.id, symbol="AAPL", qty=10, entry_price=100, current_price=100,
        stop_price=96, initial_stop_price=96, target_price=108, trailing_stop_price=96,
        high_water_mark=100, low_water_mark=100, setup_type="test", opened_at=clock,
    )
    trader.positions[managed.symbol] = managed
    trader.journal_cache[journal.id] = journal
    await repository.append_replay_journal(journal)
    await repository.upsert_replay_position(managed, trader.status.session_id)
    return trader, repository, managed, journal


@pytest.mark.asyncio
async def test_rejected_replay_exit_preserves_open_position_and_journal():
    trader, repository, managed, journal = await open_replay_position()
    trader.broker.mark_quote_stale("AAPL")

    result = await trader._exit_position(managed, "hard_stop")

    assert result.action == "exit_rejected"
    assert managed.qty == 10
    assert trader.positions["AAPL"] is managed
    assert repository.replay_positions == [managed]
    assert journal.decision != JournalDecision.EXITED
    assert journal.exit == {}
    assert journal.realized_pnl == 0
    assert trader.broker.positions["AAPL"].qty == 10


@pytest.mark.asyncio
async def test_partial_replay_exit_retains_remainder_and_reconciles_final_cash():
    trader, repository, managed, journal = await open_replay_position()
    clock = trader.market_data.current_time()
    trader.broker.set_quote(Quote(symbol="AAPL", bid=110, ask=110, last=110, volume=1000, avg_volume=100_000, timestamp=clock))

    partial = await trader._exit_position(managed, "target")

    assert partial.action == "partial_exit"
    assert partial.qty == 1
    assert managed.qty == 9
    assert trader.broker.positions["AAPL"].qty == 9
    assert repository.replay_positions == [managed]
    assert journal.decision != JournalDecision.EXITED
    assert journal.realized_pnl == 10
    assert completed_trade_ledger([journal]) == []

    trader.broker.set_quote(Quote(symbol="AAPL", bid=110, ask=110, last=110, volume=100_000, avg_volume=100_000, timestamp=clock))
    final = await trader._exit_position(managed, "target")

    assert final.action == "exit"
    assert final.qty == 9
    assert not trader.positions
    assert not repository.replay_positions
    assert journal.decision == JournalDecision.EXITED
    assert journal.realized_pnl == 100
    assert completed_trade_ledger([journal])[0].net_pnl == 100
    assert (await trader.broker.get_account()).cash == 2100


@pytest.mark.asyncio
async def test_unfilled_partial_profit_keeps_original_stop_and_retry_eligibility():
    trader, repository, managed, journal = await open_replay_position()
    trader.broker.mark_quote_stale("AAPL")

    result = await trader._partial_profit(managed)

    assert result.action == "exit_rejected"
    assert not managed.partial_profit_taken
    assert managed.stop_price == 96
    assert managed.qty == 10
    assert journal.realized_pnl == 0
    assert repository.replay_positions == [managed]


@pytest.mark.asyncio
async def test_replay_completion_halts_when_liquidation_fails():
    trader, repository, managed, journal = await open_replay_position()
    trader.broker.mark_quote_stale("AAPL")

    await trader._complete_day()

    assert trader.status.state == ReplaySessionState.HALTED
    assert trader.status.last_action == "halted_unclosed_positions"
    assert "Replay liquidation incomplete: positions remain open" in trader.status.risk_events
    assert repository.replay_positions == [managed]
    assert journal.decision != JournalDecision.EXITED


@pytest.mark.asyncio
async def test_new_replay_cannot_discard_positions_from_failed_stop():
    trader, repository, managed, _ = await open_replay_position()
    trader.broker.mark_quote_stale("AAPL")

    status = await trader.start(ReplayPracticeConfig(replay_date=date(2026, 3, 10)))

    assert status.state == ReplaySessionState.HALTED
    assert status.replay_date == date(2026, 3, 9)
    assert repository.replay_positions == [managed]


@pytest.mark.asyncio
async def test_replay_shutdown_cancels_loop_and_saves_paused_position_without_liquidating():
    trader, repository, managed, _ = await open_replay_position()
    task = asyncio.create_task(asyncio.sleep(3600))
    trader._task = task
    orders_before = await trader.orders()

    await trader.shutdown()

    assert task.cancelled()
    assert trader._task is None
    assert trader.status.state == ReplaySessionState.PAUSED
    assert repository.replay_status.state == ReplaySessionState.PAUSED
    assert repository.replay_positions == [managed]
    assert await trader.orders() == orders_before


@pytest.mark.asyncio
async def test_shutdown_waits_for_filled_entry_to_persist_before_stopping_loop():
    repository = FakeReplayRepository()
    trader = build_engine(repository)
    await trader.start(ReplayPracticeConfig(replay_date=date(2026, 3, 9)))
    trader.scanner = FakeScanner([opportunity("AAPL", trader.market_data.current_time())])
    journal_started = asyncio.Event()
    finish_journal = asyncio.Event()
    append_journal = repository.append_replay_journal

    async def delayed_journal(entry):
        journal_started.set()
        await finish_journal.wait()
        return await append_journal(entry)

    repository.append_replay_journal = delayed_journal
    trader._task = asyncio.create_task(trader.tick())
    await asyncio.wait_for(journal_started.wait(), timeout=2)
    shutdown = asyncio.create_task(trader.shutdown())
    await asyncio.sleep(0)
    assert not shutdown.done()
    finish_journal.set()
    await asyncio.wait_for(shutdown, timeout=2)

    recovered = build_engine(repository)
    await recovered.reconcile_on_startup()
    assert recovered.status.state == ReplaySessionState.PAUSED
    assert set(recovered.positions) == set(recovered.broker.positions) == {"AAPL"}
    assert recovered.positions["AAPL"].qty == recovered.broker.positions["AAPL"].qty
    assert len(repository.replay_entries) == 1
    assert (await recovered.broker.get_account()).cash == (await trader.broker.get_account()).cash


@pytest.mark.asyncio
async def test_manual_replay_tick_can_halt_for_daily_loss_without_locking_itself():
    repository = FakeReplayRepository()
    trader = build_engine(repository)
    await trader.start(ReplayPracticeConfig(replay_date=date(2026, 3, 9)))
    trader.broker.account.cash = 1700
    trader.broker.realized_pnl = -300
    trader._task = asyncio.create_task(asyncio.sleep(3600))

    result = await asyncio.wait_for(trader.tick(), timeout=2)

    assert result["action"] == "halted"
    assert trader.status.state == ReplaySessionState.HALTED
    await trader.shutdown()
