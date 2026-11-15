import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import main
from app.config import Settings
from app.domain.enums import JournalDecision, OrderSide, OrderType, PaperSessionState
from app.domain.schemas import ManagedPosition, Order, Quote, TradeJournalEntry
from app.persistence.journal import JournalRepository
from app.services.trading_engine import NancyRuntime, get_runtime

pytestmark = pytest.mark.asyncio


@pytest.mark.usefixtures("isolated_database")
async def test_shutdown_pauses_and_persists_the_running_paper_session(monkeypatch):
    settings = Settings(
        _env_file=None,
        nancy_realtime_event_brain_enabled=False,
        nancy_v4_after_hours_enabled=False,
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    async with main.app.router.lifespan_context(main.app):
        runtime = get_runtime(settings)
        await runtime.start_paper_session()
        task = runtime.paper_session._task
        assert task is not None
    assert task.done()
    assert runtime.paper_session._task is None
    restored = await JournalRepository().latest_session()
    assert restored.state == PaperSessionState.PAUSED
    assert restored.broker_state["account"]["cash"] == 2000


async def test_startup_failure_still_releases_runtime_and_database(monkeypatch):
    events = []

    @asynccontextmanager
    async def begin():
        yield SimpleNamespace(run_sync=AsyncMock())

    async def dispose():
        events.append("database_disposed")

    async def shutdown():
        events.append("runtime_stopped")

    runtime = SimpleNamespace(
        initialize=AsyncMock(side_effect=RuntimeError("reconciliation unavailable")),
        shutdown=shutdown,
    )
    monkeypatch.setattr(main, "engine", SimpleNamespace(begin=begin, dispose=dispose))
    monkeypatch.setattr(main, "get_runtime", lambda settings: runtime)
    monkeypatch.setattr(main, "install_alpha_runtime", AsyncMock())
    with pytest.raises(RuntimeError, match="reconciliation unavailable"):
        async with main.app.router.lifespan_context(main.app):
            pytest.fail("startup must not admit requests after initialization fails")
    assert events == ["runtime_stopped", "database_disposed"]


@pytest.mark.usefixtures("isolated_database")
async def test_emergency_liquidation_updates_managed_positions_journal_and_snapshot():
    runtime = NancyRuntime(Settings(_env_file=None, nancy_paper_slippage_bps=0))
    trader = runtime.paper_session
    trader.status = await runtime.repository.create_session(2000)
    quote = Quote(symbol="MSFT", bid=100, ask=100, last=100, volume=1_000_000, avg_volume=500_000)
    runtime.broker.set_quote(quote)
    entry = await runtime.broker.submit_order(
        Order(symbol="MSFT", side=OrderSide.BUY, qty=5, order_type=OrderType.MARKET)
    )
    journal = TradeJournalEntry(
        session_id=trader.status.session_id, ticker="MSFT", side="long",
        setup_type="momentum", decision=JournalDecision.ENTERED, quantity=5,
        actual_fill=entry.model_dump(mode="json"),
    )
    await runtime.repository.append_journal(journal)
    managed = ManagedPosition(
        journal_id=journal.id, symbol="MSFT", qty=5, entry_price=100, current_price=100,
        stop_price=96, initial_stop_price=96, target_price=110, trailing_stop_price=96,
        high_water_mark=100, low_water_mark=100, setup_type="momentum",
    )
    trader.positions["MSFT"] = managed
    await runtime.repository.upsert_position(managed, trader.status.session_id)
    runtime.market_data.get_quote = AsyncMock(return_value=quote)

    result = await runtime.emergency_stop(exit_positions=True)

    assert result["open_positions_remaining"] == []
    assert trader.positions == {}
    assert await runtime.repository.open_positions() == []
    assert (await runtime.repository.list_journal())[0].decision == JournalDecision.EXITED
    restored = await runtime.repository.latest_session()
    assert restored.state == PaperSessionState.HALTED
    assert restored.broker_state["positions"] == {}
    await runtime.shutdown()


@pytest.mark.usefixtures("isolated_database")
async def test_pause_during_validation_reset_applies_to_the_new_session(monkeypatch):
    runtime = NancyRuntime(Settings(_env_file=None, nancy_paper_loop_interval_seconds=999))
    entered, release = asyncio.Event(), asyncio.Event()
    original_save = runtime.repository.save_validation_config

    async def delayed_save(config):
        entered.set()
        await release.wait()
        return await original_save(config)

    monkeypatch.setattr(runtime.repository, "save_validation_config", delayed_save)
    reset = asyncio.create_task(runtime.start_paper_validation(3000))
    await entered.wait()
    pause = asyncio.create_task(runtime.pause())
    await asyncio.sleep(0)
    assert not pause.done()
    release.set()
    try:
        await asyncio.wait_for(asyncio.gather(reset, pause), timeout=5)
        assert runtime.paper_session.status.state == PaperSessionState.PAUSED
        assert runtime.paper_session._task is None
        assert (await runtime.broker.get_account()).cash == 3000
    finally:
        await runtime.shutdown()
