import pytest

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.risk import RiskManager
from app.domain.schemas import (
    EquityCurvePoint,
    ManagedPosition,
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

    async def create_session(self, starting_equity: float) -> PaperSessionStatus:
        return PaperSessionStatus(session_id="session", starting_equity=starting_equity, state="running")

    async def latest_session(self):
        return PaperSessionStatus(session_id="session", trades_today=2, realized_pnl=12.5)

    async def update_session(self, status, ending_equity: float) -> None:
        self.updated = True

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
async def test_profit_pyramiding_rejects_winner_without_current_qualifying_evidence():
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

    assert decision.action == "pyramid_rejected"
    assert managed.pyramid_count == 0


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
