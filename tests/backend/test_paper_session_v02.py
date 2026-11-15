import asyncio

import pytest

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.enums import (
    JournalDecision,
    OrderSide,
    OrderStatus,
    OrderType,
    PaperSessionState,
)
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.risk import RiskManager
from app.domain.schemas import (
    EquityCurvePoint,
    ManagedPosition,
    Order,
    PaperSessionStatus,
    Quote,
    TradeJournalEntry,
)
from app.persistence.journal import AnalyticsEngine
from app.services.paper_session import AutonomousPaperTrader


class FakeRepository:
    def __init__(self, positions: list[ManagedPosition] | None = None) -> None:
        self.positions = positions or []
        self.entries: list[TradeJournalEntry] = []
        self.curve: list[EquityCurvePoint] = []
        self.updated = False
        self.saved_status = None

    async def create_session(self, starting_equity: float) -> PaperSessionStatus:
        return PaperSessionStatus(session_id="session", starting_equity=starting_equity, state="running")

    async def latest_session(self):
        if self.saved_status is not None:
            return self.saved_status.model_copy(deep=True)
        return PaperSessionStatus(session_id="session", trades_today=2, realized_pnl=12.5)

    async def update_session(self, status, ending_equity: float) -> None:
        self.updated = True
        self.saved_status = status.model_copy(deep=True)

    async def append_journal(self, entry):
        self.entries.append(entry)
        return entry

    async def update_journal(self, entry):
        self.entries = [entry if item.id == entry.id else item for item in self.entries]

    async def list_journal(self, session_id=None, limit=100):
        return self.entries[-limit:]

    async def upsert_position(self, position, session_id):
        self.positions = [item for item in self.positions if item.id != position.id] + [position]

    async def close_position(self, position):
        self.positions = [item for item in self.positions if item.id != position.id]

    async def open_positions(self):
        return self.positions

    async def append_equity(self, session_id, point):
        self.curve.append(point)

    async def equity_curve(self, session_id=None, limit=250):
        return self.curve[-limit:]

    async def save_eod_report(self, report):
        return report


class EmptyScanner:
    async def scan(self, *args, **kwargs):
        return []


class FakeMarketData(AlpacaBasicProvider):
    def __init__(self):
        super().__init__(Settings())
        self.current = Quote(symbol="MSFT", bid=105, ask=105.2, last=105.1, volume=2_000_000, avg_volume=500_000)

    async def get_quote(self, symbol: str) -> Quote:
        return self.current.model_copy(update={"symbol": symbol})


def build_engine(repository: FakeRepository, scanner=None) -> AutonomousPaperTrader:
    settings = Settings(nancy_paper_loop_interval_seconds=999)
    broker = PaperBroker(starting_equity=2000, slippage_bps=0)
    market_data = FakeMarketData()
    return AutonomousPaperTrader(
        settings=settings,
        broker=broker,
        market_data=market_data,
        scanner=scanner or EmptyScanner(),
        risk=RiskManager(settings),
        execution=ExecutionIntelligenceEngine(),
        repository=repository,
        analytics=AnalyticsEngine(),
    )


@pytest.mark.asyncio
async def test_zero_trade_day_is_valid():
    repository = FakeRepository()
    engine = build_engine(repository)

    await engine.start()
    result = await engine.tick()

    assert result["entries"] == []
    assert (await engine.get_status()).trades_today == 0


@pytest.mark.asyncio
async def test_profit_pyramiding_adds_only_to_confirmed_winner():
    managed = ManagedPosition(
        journal_id="journal",
        symbol="MSFT",
        qty=2,
        entry_price=100,
        current_price=105,
        stop_price=96,
        initial_stop_price=96,
        target_price=120,
        trailing_stop_price=96,
        high_water_mark=105,
        low_water_mark=100,
        setup_type="momentum",
    )
    repository = FakeRepository([managed])
    engine = build_engine(repository)
    engine.status.session_id = "session"
    engine.positions[managed.symbol] = managed
    engine.broker.set_quote(Quote(symbol="MSFT", bid=100, ask=100.1, last=100, volume=2_000_000, avg_volume=500_000))
    await engine.broker.submit_order(
        __import__("app.domain.schemas", fromlist=["Order"]).Order(
            symbol="MSFT",
            side=__import__("app.domain.enums", fromlist=["OrderSide"]).OrderSide.BUY,
            qty=2,
            order_type=__import__("app.domain.enums", fromlist=["OrderType"]).OrderType.MARKET,
        )
    )

    decision = await engine._pyramid(managed, 105)

    assert decision.action == "pyramided_winner"
    assert managed.pyramid_count == 1


@pytest.mark.asyncio
async def test_restart_reconciliation_restores_open_positions():
    managed = ManagedPosition(
        journal_id="journal",
        symbol="MSFT",
        qty=2,
        entry_price=100,
        current_price=101,
        stop_price=96,
        initial_stop_price=96,
        target_price=108,
        trailing_stop_price=96,
        high_water_mark=101,
        low_water_mark=100,
        setup_type="momentum",
    )
    repository = FakeRepository([managed])
    engine = build_engine(repository)

    await engine.reconcile_on_startup()

    assert "MSFT" in engine.positions
    assert "MSFT" in engine.broker.positions
    assert engine.status.trades_today == 2


@pytest.mark.asyncio
async def test_emergency_halt_blocks_session_ticks():
    repository = FakeRepository()
    engine = build_engine(repository)
    await engine.start()

    await engine.emergency_halt("test emergency")
    result = await engine.tick()

    assert result["action"] == "skipped"
    assert "halted" in result["reason"]


@pytest.mark.asyncio
async def test_user_halt_can_resume_paper_session():
    repository = FakeRepository()
    engine = build_engine(repository)
    await engine.start()

    await engine.emergency_halt("User emergency halt")
    resumed = await engine.resume()

    assert resumed.state == "running"
    assert "User emergency halt" not in resumed.risk_events


@pytest.mark.asyncio
async def test_daily_loss_halt_cannot_resume_without_manual_recovery():
    repository = FakeRepository()
    engine = build_engine(repository)
    await engine.start()

    await engine.emergency_halt("Daily loss halt")
    resumed = await engine.resume()

    assert resumed.state == "halted"
    assert resumed.last_action == "resume_blocked"


async def funded_position(engine, repository, qty=5):
    engine.status.session_id = engine.status.session_id or "session"
    engine.broker.set_quote(Quote(
        symbol="MSFT", bid=100, ask=100, last=100,
        volume=2_000_000, avg_volume=500_000,
    ))
    order = await engine.broker.submit_order(Order(
        symbol="MSFT", side=OrderSide.BUY, qty=qty, order_type=OrderType.MARKET,
    ))
    journal = TradeJournalEntry(
        session_id=engine.status.session_id, ticker="MSFT", side="long",
        setup_type="momentum", decision=JournalDecision.ENTERED,
        quantity=qty, position_value=qty * 100, actual_fill=order.model_dump(mode="json"),
    )
    await repository.append_journal(journal)
    managed = ManagedPosition(
        journal_id=journal.id, symbol="MSFT", qty=qty, entry_price=100,
        current_price=100, stop_price=96, initial_stop_price=96, target_price=110,
        trailing_stop_price=96, high_water_mark=100, low_water_mark=100,
        setup_type="momentum",
    )
    engine.positions[managed.symbol] = managed
    await repository.upsert_position(managed, engine.status.session_id)
    return managed, journal, order


@pytest.mark.asyncio
async def test_restart_restores_complete_paper_account_through_database(tmp_path, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.persistence import journal as journal_module
    from app.persistence.models import Base

    database = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'restart.db'}")
    monkeypatch.setattr(journal_module, "SessionLocal", async_sessionmaker(database, expire_on_commit=False))
    try:
        async with database.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        repository = journal_module.JournalRepository()
        original = build_engine(repository)
        original.status = await repository.create_session(2000)
        managed, _journal, entry_order = await funded_position(original, repository)
        original.broker.set_quote(Quote(
            symbol="MSFT", bid=110, ask=110, last=110,
            volume=2_000_000, avg_volume=500_000,
        ))
        await original._partial_profit(managed)
        original.status.trades_today = 1
        await original._save_status(await original.broker.get_account())
        expected = (await original.broker.get_account()).model_copy(deep=True)

        restarted = build_engine(repository)
        await restarted.reconcile_on_startup()
        account = await restarted.broker.get_account()

        assert restarted.status.state == PaperSessionState.STOPPED
        assert account.cash == expected.cash
        assert account.equity == expected.equity
        assert account.realized_pnl == expected.realized_pnl == 20
        assert restarted.positions["MSFT"].qty == 3
        assert len(await restarted.broker.get_orders()) == 2
        assert restarted.broker.peak_equity == original.broker.peak_equity
        repeated = await restarted.broker.submit_order(entry_order.model_copy(update={"id": "repeated"}))
        assert repeated.status == OrderStatus.REJECTED
        assert repeated.rejection_reason == "Duplicate client order id"
    finally:
        await database.dispose()


@pytest.mark.asyncio
async def test_legacy_reconciliation_does_not_create_free_cash_or_resume():
    repository = FakeRepository()
    original = build_engine(repository)
    managed, _, _ = await funded_position(original, repository)
    restarted = build_engine(repository)

    await restarted.reconcile_on_startup()

    assert restarted.broker.account.cash == 2000 + 12.5 - managed.qty * managed.entry_price
    assert restarted.status.state == PaperSessionState.HALTED
    assert (await restarted.resume()).last_action == "resume_blocked"


@pytest.mark.asyncio
async def test_restart_preserves_daily_loss_halt():
    repository = FakeRepository()
    original = build_engine(repository)
    original.status.session_id = "session"
    await original.emergency_halt("Daily loss halt")
    restarted = build_engine(repository)

    await restarted.reconcile_on_startup()

    assert restarted.status.state == PaperSessionState.HALTED
    assert (await restarted.resume()).state == PaperSessionState.HALTED


@pytest.mark.asyncio
async def test_inconsistent_restart_snapshot_fails_closed():
    repository = FakeRepository()
    original = build_engine(repository)
    managed, _, _ = await funded_position(original, repository)
    await original._save_status(await original.broker.get_account())
    repository.saved_status.broker_state["positions"][managed.symbol]["qty"] += 1
    restarted = build_engine(repository)

    await restarted.reconcile_on_startup()

    assert restarted.status.state == PaperSessionState.HALTED
    assert "Startup reconciliation failed" in restarted.status.risk_events[-1]


@pytest.mark.asyncio
async def test_rejected_exit_keeps_position_managed_and_journal_open():
    repository = FakeRepository()
    engine = build_engine(repository)
    managed, journal, _ = await funded_position(engine, repository)
    engine.broker.mark_quote_stale(managed.symbol)

    result = await engine._exit_position(managed, "hard_stop")

    assert result.action == "exit_rejected"
    assert managed.qty == 5
    assert managed.symbol in engine.positions
    assert repository.positions == [managed]
    assert journal.decision != JournalDecision.EXITED
    assert journal.exit == {}
    assert journal.realized_pnl == 0


@pytest.mark.asyncio
async def test_partial_exit_keeps_remainder_and_accumulates_realized_profit():
    repository = FakeRepository()
    engine = build_engine(repository)
    managed, journal, _ = await funded_position(engine, repository)
    engine.broker.set_quote(Quote(
        symbol="MSFT", bid=110, ask=110, last=110, volume=1000, avg_volume=500_000,
    ))

    partial = await engine._exit_position(managed, "hard_stop")

    assert partial.action == "exit_partial"
    assert managed.qty == engine.broker.positions["MSFT"].qty == 4
    assert repository.positions == [managed]
    assert journal.realized_pnl == 10
    assert journal.exit == {}
    assert journal.decision != JournalDecision.EXITED

    engine.broker.set_quote(Quote(
        symbol="MSFT", bid=120, ask=120, last=120, volume=2_000_000, avg_volume=500_000,
    ))
    final = await engine._exit_position(managed, "hard_stop")

    assert final.action == "exit"
    assert managed.symbol not in engine.positions
    assert repository.positions == []
    assert journal.decision == JournalDecision.EXITED
    assert journal.realized_pnl == (await engine.broker.get_account()).realized_pnl == 90
    assert journal.pnl_pct == 90 / 500
    from app.domain.performance import completed_trade_ledger

    # Force reconstruction from actual fills and prove the final order is not
    # counted twice through exit + management records.
    journal.realized_pnl = 0
    journal.exit["order"]["fees"] = 1
    journal.exit["order"]["slippage"] = 0.2
    ledger = completed_trade_ledger([journal])
    assert ledger[0].net_pnl == 89
    assert ledger[0].fees == 1
    assert ledger[0].slippage == 0.2


@pytest.mark.asyncio
async def test_partial_profit_is_counted_in_final_trade_profit():
    repository = FakeRepository()
    engine = build_engine(repository)
    managed, journal, _ = await funded_position(engine, repository, qty=4)
    engine.broker.set_quote(Quote(
        symbol="MSFT", bid=110, ask=110, last=110, volume=2_000_000, avg_volume=500_000,
    ))
    await engine._partial_profit(managed)
    assert journal.realized_pnl == 20
    assert managed.qty == 2

    engine.broker.set_quote(Quote(
        symbol="MSFT", bid=120, ask=120, last=120, volume=2_000_000, avg_volume=500_000,
    ))
    await engine._exit_position(managed, "target")

    assert journal.realized_pnl == (await engine.broker.get_account()).realized_pnl == 60


@pytest.mark.asyncio
async def test_rejected_partial_profit_does_not_change_protection_or_profit_state():
    repository = FakeRepository()
    engine = build_engine(repository)
    managed, journal, _ = await funded_position(engine, repository)
    engine.broker.set_market_open(False)

    result = await engine._partial_profit(managed)

    assert result.action == "partial_profit_rejected"
    assert managed.qty == 5
    assert managed.partial_profit_taken is False
    assert managed.stop_price == 96
    assert journal.realized_pnl == 0


@pytest.mark.asyncio
async def test_pyramiding_updates_managed_cost_basis_and_trade_totals():
    repository = FakeRepository()
    engine = build_engine(repository)
    managed, journal, _ = await funded_position(engine, repository, qty=2)
    engine.broker.set_quote(Quote(
        symbol="MSFT", bid=110, ask=110, last=110, volume=2_000_000, avg_volume=500_000,
    ))

    result = await engine._pyramid(managed, 110)

    assert result.action == "pyramided_winner"
    assert managed.entry_price == engine.broker.positions["MSFT"].avg_entry_price
    assert journal.quantity == managed.qty
    assert journal.position_value == pytest.approx(managed.qty * managed.entry_price)
    await engine._exit_position(managed, "target")
    assert journal.realized_pnl == (await engine.broker.get_account()).realized_pnl


@pytest.mark.asyncio
async def test_pause_resume_and_shutdown_release_loop_without_liquidation():
    repository = FakeRepository()
    engine = build_engine(repository)
    managed, _, _ = await funded_position(engine, repository)
    await engine.start()
    first_task = engine._task
    await engine.pause()

    assert first_task.done()
    assert engine._task is None
    await engine.resume()
    resumed_task = engine._task
    assert resumed_task is not first_task
    await engine.shutdown()

    assert resumed_task.done()
    assert engine._task is None
    assert engine.status.state == PaperSessionState.PAUSED
    assert managed.symbol in engine.positions
    assert repository.saved_status.broker_state["account"]["cash"] == 1500


@pytest.mark.asyncio
async def test_shutdown_waits_for_inflight_tick_to_persist_before_cancelling():
    repository = FakeRepository()
    engine = build_engine(repository)
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_tick():
        entered.set()
        await release.wait()
        await engine._save_status(await engine.broker.get_account())
        return {"action": "tick"}

    engine._tick = delayed_tick
    engine.status.state = PaperSessionState.RUNNING
    engine.status.session_id = "session"
    engine._task = asyncio.create_task(engine._loop())
    await entered.wait()
    shutdown = asyncio.create_task(engine.shutdown())
    await asyncio.sleep(0)
    assert not shutdown.done()
    release.set()
    await asyncio.wait_for(shutdown, timeout=1)

    assert engine._task is None
    assert repository.saved_status.state == PaperSessionState.PAUSED


@pytest.mark.asyncio
@pytest.mark.parametrize("partial_fill", [False, True])
async def test_stop_does_not_report_completed_liquidation_with_remaining_exposure(partial_fill):
    repository = FakeRepository()
    engine = build_engine(repository)
    managed, _, _ = await funded_position(engine, repository)
    engine.broker.set_market_open(partial_fill)
    engine.broker.set_quote(Quote(
        symbol="MSFT", bid=110, ask=110, last=110, volume=1000, avg_volume=500_000,
    ))

    result = await engine.stop(generate_report=True)

    assert isinstance(result, PaperSessionStatus)
    assert result.state == PaperSessionState.HALTED
    assert result.last_action == "liquidation_incomplete"
    assert managed.symbol in engine.positions
    assert any("Incomplete liquidation" in event for event in result.risk_events)
    assert (await engine.resume()).last_action == "resume_blocked"

    engine.broker.set_market_open(True)
    engine.broker.set_quote(Quote(
        symbol="MSFT", bid=110, ask=110, last=110, volume=2_000_000, avg_volume=500_000,
    ))
    retried = await engine.stop(generate_report=False)

    assert retried.state == PaperSessionState.STOPPED
    assert engine.positions == {}
    assert not any("Incomplete liquidation" in event for event in retried.risk_events)


@pytest.mark.asyncio
async def test_alpha_learns_and_cools_down_only_after_actual_final_exit():
    from types import SimpleNamespace

    from app.services.alpha_traders import AlphaPaperTrader

    repository = FakeRepository()
    base = build_engine(repository)
    learned = []
    engine = AlphaPaperTrader(
        settings=base.settings, broker=base.broker, market_data=base.market_data,
        scanner=base.scanner, risk=base.risk, execution=base.execution,
        repository=repository, analytics=base.analytics,
        alpha=SimpleNamespace(record_trade=learned.append),
    )
    managed, _, _ = await funded_position(engine, repository)
    engine.broker.set_market_open(False)
    await engine._exit_position(managed, "alpha_stop")
    assert engine._entry_cooldowns == {}
    assert learned == []

    engine.broker.set_market_open(True)
    engine.broker.set_quote(Quote(
        symbol="MSFT", bid=110, ask=110, last=110, volume=1000, avg_volume=500_000,
    ))
    await engine._exit_position(managed, "alpha_stop")
    assert engine._entry_cooldowns == {}
    assert learned == []

    engine.broker.set_quote(Quote(
        symbol="MSFT", bid=110, ask=110, last=110, volume=2_000_000, avg_volume=500_000,
    ))
    await engine._exit_position(managed, "alpha_stop")
    assert "MSFT" in engine._entry_cooldowns
    assert len(learned) == 1
    assert learned[0].decision == JournalDecision.EXITED


@pytest.mark.asyncio
async def test_resuming_a_fresh_account_creates_persistent_session():
    repository = FakeRepository()
    engine = build_engine(repository)
    try:
        resumed = await engine.resume()

        assert resumed.session_id == "session"
        assert resumed.state == PaperSessionState.RUNNING
        assert repository.saved_status.session_id == "session"
        assert repository.saved_status.broker_state["account"]["cash"] == 2000
    finally:
        await engine.shutdown()
