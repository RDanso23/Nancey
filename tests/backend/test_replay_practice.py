from datetime import UTC, date, datetime, timedelta

import pytest

from app.adapters.market_data.replay import HistoricalReplayProvider
from app.config import Settings
from app.domain.enums import (
    DecisionReasonCode,
    InformationStatus,
    JournalDecision,
    ReplaySessionState,
    ReplaySpeed,
    SignalDirection,
)
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.performance import (
    assert_reconciled,
    completed_trade_ledger,
    opportunity_accounting,
    reconcile_completed_trade_ledger,
)
from app.domain.risk import RiskManager
from app.domain.schemas import (
    CompositeOpportunity,
    DataFreshness,
    EquityCurvePoint,
    InformationProvenance,
    ManagedPosition,
    Quote,
    ReplayDayReport,
    ReplayPracticeConfig,
    ReplayPracticeStatus,
    ScannerMetrics,
    ScannerSnapshot,
    TradeJournalEntry,
)
from app.services.replay_session import ReplayPracticeTrader


class FakeReplayRepository:
    def __init__(self) -> None:
        self.replay_status: ReplayPracticeStatus | None = None
        self.replay_entries: list[TradeJournalEntry] = []
        self.paper_entries: list[TradeJournalEntry] = []
        self.paper_balance = 12_345.67
        self.paper_orders: list[dict] = []
        self.paper_positions: list[ManagedPosition] = []
        self.replay_positions: list[ManagedPosition] = []
        self.replay_curve: list[EquityCurvePoint] = []
        self.replay_reports: list[ReplayDayReport] = []

    async def create_replay_session(self, config: ReplayPracticeConfig) -> ReplayPracticeStatus:
        self.replay_status = ReplayPracticeStatus(
            session_id="replay-session",
            state=ReplaySessionState.RUNNING,
            replay_date=config.replay_date,
            speed=config.speed,
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            starting_equity=config.starting_balance,
            current_equity=config.starting_balance,
        )
        return self.replay_status

    async def latest_replay_session(self):
        return self.replay_status

    async def update_replay_session(self, status):
        self.replay_status = status.model_copy(deep=True)

    async def append_replay_journal(self, entry):
        self.replay_entries.append(entry)
        return entry

    async def update_replay_journal(self, entry):
        self.replay_entries = [entry if item.id == entry.id else item for item in self.replay_entries]

    async def list_replay_journal(self, session_id=None, limit=100):
        return self.replay_entries[-limit:]

    async def upsert_replay_position(self, position, session_id):
        self.replay_positions = [item for item in self.replay_positions if item.id != position.id] + [position]

    async def close_replay_position(self, position):
        self.replay_positions = [item for item in self.replay_positions if item.id != position.id]

    async def replay_open_positions(self, session_id=None):
        return self.replay_positions

    async def append_replay_equity(self, session_id, point):
        self.replay_curve.append(point)

    async def replay_equity_curve(self, session_id=None, limit=250):
        return self.replay_curve[-limit:]

    async def save_replay_report(self, report):
        self.replay_reports.append(report)
        return report

    async def latest_replay_report(self, session_id=None):
        return self.replay_reports[-1] if self.replay_reports else None

    async def append_journal(self, entry):
        self.paper_entries.append(entry)
        return entry

    async def list_journal(self, session_id=None, limit=100):
        return self.paper_entries[-limit:]


class FakeScanner:
    def __init__(self, opportunities: list[CompositeOpportunity]) -> None:
        self.opportunities = opportunities

    async def scan_snapshot(self, account, positions, risk_meter, limit=30):
        del account, positions, risk_meter
        return ScannerSnapshot(
            opportunities=self.opportunities[:limit],
            metrics=ScannerMetrics(
                symbols_scanned=len(self.opportunities),
                raw_strategy_signals=len(self.opportunities),
                qualified_symbols=len(self.opportunities),
            ),
        )


def build_engine(
    repository: FakeReplayRepository,
    settings: Settings | None = None,
) -> ReplayPracticeTrader:
    settings = settings or Settings(
        nancy_max_simultaneous_positions=8,
        nancy_max_position_concentration_pct=0.18,
        nancy_paper_slippage_bps=0,
    )
    return ReplayPracticeTrader(
        settings=settings,
        risk=RiskManager(settings),
        execution=ExecutionIntelligenceEngine(),
        repository=repository,
        auto_loop=False,
    )


def opportunity(symbol: str, clock: datetime, *, score: int = 95, stale: bool = False, direction=SignalDirection.LONG):
    quote = Quote(
        symbol=symbol,
        bid=99.8,
        ask=100.0,
        last=99.9,
        volume=2_000_000,
        avg_volume=500_000,
        timestamp=clock if not stale else clock - timedelta(minutes=10),
    )
    freshness = DataFreshness(
        source_timestamp=quote.timestamp,
        received_timestamp=clock,
        age_seconds=0 if not stale else 600,
        stale_threshold_seconds=90,
        stale=stale,
    )
    return CompositeOpportunity(
        symbol=symbol,
        ticker=symbol,
        direction=direction,
        score=score,
        composite_opportunity_score=score,
        opportunity_score=score,
        trend_score=92,
        chart_score=88,
        catalyst_score=70,
        execution_score=95,
        risk_meter=10,
        strategy="momentum",
        thesis="Replay test opportunity",
        quote=quote,
        provenance=InformationProvenance(
            source="replay-test",
            public_status=InformationStatus.PUBLIC,
            verification_status="test",
            reliability=1.0,
        ),
        volume_liquidity_score=95,
        volatility_score=75,
        proposed_entry=100,
        stop=96,
        targets=[108],
        reward_risk=2,
        spread=quote.spread,
        expected_slippage=0.02,
        data_freshness=freshness,
        freshness_by_feed={"quotes": freshness},
    )


@pytest.mark.asyncio
async def test_replay_can_run_historical_day_while_real_market_status_is_irrelevant():
    repository = FakeReplayRepository()
    engine = build_engine(repository)

    status = await engine.start(
        ReplayPracticeConfig(
            replay_date=date(2026, 3, 9),
            starting_balance=2000,
            speed=ReplaySpeed.ONE_X,
        )
    )

    assert status.state == ReplaySessionState.RUNNING
    assert status.mode == "replay_practice"
    assert status.market_session.orders_allowed is True
    assert status.market_session.as_of_america_new_york.date() == date(2026, 3, 9)


@pytest.mark.asyncio
async def test_replay_weekend_completes_without_executable_orders():
    repository = FakeReplayRepository()
    engine = build_engine(repository)

    status = await engine.start(
        ReplayPracticeConfig(replay_date=date(2026, 8, 15), starting_balance=2000)
    )

    assert status.state == ReplaySessionState.COMPLETED
    assert status.nancy_state == "MARKET CLOSED"
    assert status.trades_today == 0


@pytest.mark.asyncio
async def test_replay_holiday_completes_without_trades():
    repository = FakeReplayRepository()
    engine = build_engine(repository)

    status = await engine.start(
        ReplayPracticeConfig(replay_date=date(2026, 7, 3), starting_balance=2000)
    )

    assert status.state == ReplaySessionState.COMPLETED
    assert status.market_session.is_holiday is True
    assert status.trades_today == 0


@pytest.mark.asyncio
async def test_historical_provider_prevents_lookahead_bars():
    provider = HistoricalReplayProvider(Settings(), date(2026, 3, 9))
    open_time, _ = provider.session_bounds()
    provider.set_time(open_time + timedelta(minutes=15))

    early_bars = await provider.get_bars("AAPL", limit=500)
    provider.set_time(open_time + timedelta(minutes=45))
    later_bars = await provider.get_bars("AAPL", limit=500)

    assert early_bars
    assert max(bar.timestamp for bar in early_bars) <= open_time + timedelta(minutes=15)
    assert len(later_bars) > len(early_bars)
    assert all(bar.timestamp <= provider.current_time() for bar in later_bars)


@pytest.mark.asyncio
async def test_replay_pause_resume():
    repository = FakeReplayRepository()
    engine = build_engine(repository)
    await engine.start(ReplayPracticeConfig(replay_date=date(2026, 3, 9), speed=ReplaySpeed.TWENTY_X))

    paused = await engine.pause()
    resumed = await engine.resume()

    assert paused.state == ReplaySessionState.PAUSED
    assert resumed.state == ReplaySessionState.RUNNING


@pytest.mark.asyncio
async def test_replay_step_tick_advances_simulated_clock():
    repository = FakeReplayRepository()
    engine = build_engine(repository)
    await engine.start(ReplayPracticeConfig(replay_date=date(2026, 3, 9), speed=ReplaySpeed.TWENTY_X))
    before = engine.status.simulated_clock

    result = await engine.tick()

    assert result["action"] == "replay_tick"
    assert engine.status.simulated_clock > before


@pytest.mark.asyncio
async def test_stopped_replay_reports_watching_not_scanning():
    repository = FakeReplayRepository()
    engine = build_engine(repository)
    await engine.start(ReplayPracticeConfig(replay_date=date(2026, 3, 9), speed=ReplaySpeed.TWENTY_X))

    await engine.stop(generate_report=False)
    status = await engine.get_status()

    assert status.state == ReplaySessionState.STOPPED
    assert status.nancy_state == "WATCHING"


@pytest.mark.asyncio
async def test_replay_allows_multiple_simultaneous_positions_when_risk_permits():
    repository = FakeReplayRepository()
    engine = build_engine(repository)
    await engine.start(ReplayPracticeConfig(replay_date=date(2026, 3, 9), speed=ReplaySpeed.TWENTY_X))
    assert engine.market_data is not None
    clock = engine.market_data.current_time()
    engine.scanner = FakeScanner([opportunity("AAPL", clock), opportunity("NVDA", clock)])

    await engine.tick()

    assert len(engine.positions) == 2
    assert engine.status.trades_today == 2


@pytest.mark.asyncio
async def test_replay_enforces_four_trade_daily_maximum():
    repository = FakeReplayRepository()
    settings = Settings(
        nancy_max_trades_per_day=4,
        nancy_max_simultaneous_positions=10,
        nancy_max_position_concentration_pct=0.18,
        nancy_paper_slippage_bps=0,
    )
    engine = build_engine(repository, settings)
    await engine.start(ReplayPracticeConfig(replay_date=date(2026, 3, 9), speed=ReplaySpeed.TWENTY_X))
    clock = engine.market_data.current_time()
    symbols = ["AAPL", "MSFT", "NVDA", "TSLA", "AMD", "META"]
    engine.scanner = FakeScanner([opportunity(symbol, clock) for symbol in symbols])

    await engine.tick()

    assert engine.status.trades_today == 4
    assert len(engine.positions) == 4


@pytest.mark.asyncio
async def test_stale_or_missing_historical_data_fails_closed():
    repository = FakeReplayRepository()
    engine = build_engine(repository)
    await engine.start(ReplayPracticeConfig(replay_date=date(2026, 3, 9), speed=ReplaySpeed.TWENTY_X))
    clock = engine.market_data.current_time()
    engine.scanner = FakeScanner([opportunity("AAPL", clock, stale=True)])

    await engine.tick()

    assert engine.status.trades_today == 0
    assert not engine.positions
    assert repository.replay_entries[-1].decision == JournalDecision.REJECTED


def test_historical_market_open_close_times_follow_xnys_calendar():
    provider = HistoricalReplayProvider(Settings(), date(2026, 3, 9))
    open_time, close_time = provider.session_bounds()

    assert open_time.hour == 13
    assert open_time.minute == 30
    assert close_time.hour == 20
    assert close_time.minute == 0


def test_replay_early_close_session_uses_real_exchange_close():
    provider = HistoricalReplayProvider(Settings(), date(2026, 11, 27))
    _, close_time = provider.session_bounds()

    close_ny = close_time.astimezone(provider.market_clock.status(close_time).as_of_america_new_york.tzinfo)
    assert close_ny.hour == 13
    assert close_ny.minute == 0


@pytest.mark.asyncio
async def test_replay_crash_restart_recovers_paused_state_and_positions():
    repository = FakeReplayRepository()
    first = build_engine(repository)
    await first.start(ReplayPracticeConfig(replay_date=date(2026, 3, 9), speed=ReplaySpeed.TWENTY_X))
    clock = first.market_data.current_time()
    first.scanner = FakeScanner([opportunity("AAPL", clock)])
    await first.tick()

    second = build_engine(repository)
    await second.reconcile_on_startup()

    assert second.status.state == ReplaySessionState.PAUSED
    assert "AAPL" in second.positions
    assert second.broker is not None
    assert "AAPL" in second.broker.positions


@pytest.mark.asyncio
async def test_replay_journal_is_separate_from_paper_journal():
    repository = FakeReplayRepository()
    paper = TradeJournalEntry(ticker="SPY", side="buy", setup_type="paper")
    replay = TradeJournalEntry(session_id="replay-session", ticker="AAPL", side="buy", setup_type="replay")

    await repository.append_journal(paper)
    await repository.append_replay_journal(replay)

    assert [entry.ticker for entry in await repository.list_journal()] == ["SPY"]
    assert [entry.ticker for entry in await repository.list_replay_journal()] == ["AAPL"]


@pytest.mark.asyncio
async def test_replay_state_counters_and_account_do_not_contaminate_paper_state():
    repository = FakeReplayRepository()
    repository.paper_entries = [
        TradeJournalEntry(session_id="paper-session", ticker="SPY", side="long", setup_type="paper")
    ]
    engine = build_engine(repository)
    await engine.start(ReplayPracticeConfig(replay_date=date(2026, 3, 9), speed=ReplaySpeed.TWENTY_X))
    clock = engine.market_data.current_time()
    engine.scanner = FakeScanner([opportunity("AAPL", clock)])

    await engine.tick()
    status = await engine.get_status()

    assert status.replay_trades_used == 1
    assert status.paper_trades_used == 0
    assert status.live_trades_used == 0
    assert repository.paper_balance == 12_345.67
    assert [entry.ticker for entry in repository.paper_entries] == ["SPY"]
    assert [entry.ticker for entry in repository.replay_entries] == ["AAPL"]
    assert repository.paper_orders == []
    assert repository.paper_positions == []
    assert status.current_equity != repository.paper_balance


@pytest.mark.asyncio
async def test_replay_report_uses_completed_trade_ledger_for_pnl_and_expectancy():
    repository = FakeReplayRepository()
    engine = build_engine(repository)
    engine.status = ReplayPracticeStatus(
        session_id="replay-session",
        replay_date=date(2026, 4, 29),
        starting_equity=2000,
        current_equity=1999.09,
    )
    now = datetime(2026, 4, 29, 14, 0, tzinfo=UTC)
    repository.replay_entries = [
        TradeJournalEntry(
            session_id="replay-session",
            ticker="AAPL",
            side="long",
            setup_type="momentum",
            decision=JournalDecision.EXITED,
            realized_pnl=16.20,
            timestamp=now,
            exit={"timestamp": (now + timedelta(minutes=20)).isoformat()},
        ),
        TradeJournalEntry(
            session_id="replay-session",
            ticker="MSFT",
            side="long",
            setup_type="breakout",
            decision=JournalDecision.EXITED,
            realized_pnl=-13.75,
            timestamp=now + timedelta(minutes=1),
            exit={"timestamp": (now + timedelta(minutes=30)).isoformat()},
        ),
        TradeJournalEntry(
            session_id="replay-session",
            ticker="NVDA",
            side="long",
            setup_type="trend",
            decision=JournalDecision.EXITED,
            realized_pnl=-3.36,
            timestamp=now + timedelta(minutes=2),
            exit={"timestamp": (now + timedelta(minutes=40)).isoformat()},
        ),
    ]

    report = await engine.generate_report()

    assert sum(item.net_pnl for item in report.completed_trade_ledger) == pytest.approx(report.profit_loss)
    assert report.profit_loss == pytest.approx(-0.91)
    assert report.reconciliation is not None
    assert report.reconciliation.reconciled is True
    assert report.reconciliation.reported_net_pnl == pytest.approx(-0.91)
    assert report.average_winner == pytest.approx(16.20)
    assert report.average_loser == pytest.approx(-8.56, abs=0.01)
    assert report.expectancy == pytest.approx(-0.30)
    assert report.number_of_trades == 3
    assert report.winners == 1
    assert report.losers == 2


def test_completed_trade_reconciliation_fails_when_ledger_and_equity_disagree():
    now = datetime(2026, 4, 29, 14, 0, tzinfo=UTC)
    journal = [
        TradeJournalEntry(ticker="AAPL", side="long", setup_type="momentum", decision=JournalDecision.EXITED, realized_pnl=16.20, timestamp=now),
        TradeJournalEntry(ticker="MSFT", side="long", setup_type="breakout", decision=JournalDecision.EXITED, realized_pnl=-13.75, timestamp=now),
        TradeJournalEntry(ticker="NVDA", side="long", setup_type="trend", decision=JournalDecision.EXITED, realized_pnl=-13.75, timestamp=now),
    ]
    ledger = completed_trade_ledger(journal)

    reconciliation = reconcile_completed_trade_ledger(ledger, starting_equity=2000, ending_equity=1999.09)

    assert reconciliation.ledger_net_pnl != reconciliation.reported_net_pnl
    assert reconciliation.reconciled is False
    with pytest.raises(ValueError):
        assert_reconciled(reconciliation)


def test_composite_rejection_accounting_dedupes_raw_strategy_rows():
    now = datetime(2026, 4, 29, 14, 0, tzinfo=UTC)
    raw_signals = [
        {"strategy": "momo-a", "family": "momentum"},
        {"strategy": "momo-b", "family": "momentum"},
        {"strategy": "breakout-a", "family": "breakout"},
        {"strategy": "breakout-b", "family": "breakout"},
    ]
    journal = [
        TradeJournalEntry(
            session_id="replay-session",
            ticker="AAPL",
            side="long",
            setup_type="momentum",
            decision=JournalDecision.REJECTED,
            timestamp=now,
            scanner_context={"raw_strategy_signals": raw_signals},
        ),
        TradeJournalEntry(
            session_id="replay-session",
            ticker="AAPL",
            side="long",
            setup_type="breakout",
            decision=JournalDecision.REJECTED,
            timestamp=now + timedelta(seconds=1),
            scanner_context={"raw_strategy_signals": raw_signals[:2]},
        ),
    ]

    accounting = opportunity_accounting(journal)

    assert accounting.raw_strategy_detections == 4
    assert accounting.duplicate_correlated_signals_suppressed == 2
    assert accounting.composite_opportunities_created == 1
    assert accounting.composite_opportunities_evaluated == 1
    assert accounting.composite_opportunities_rejected == 1
    assert accounting.executed_trades == 0


@pytest.mark.asyncio
async def test_options_without_historical_contract_data_are_marked_unavailable():
    repository = FakeReplayRepository()
    engine = build_engine(repository)
    await engine.start(ReplayPracticeConfig(replay_date=date(2026, 3, 9), speed=ReplaySpeed.TWENTY_X))
    clock = engine.market_data.current_time()
    engine.scanner = FakeScanner([opportunity("AAPL", clock, direction=SignalDirection.LONG_CALL)])

    await engine.tick()

    assert engine.status.trades_today == 0
    assert DecisionReasonCode.HISTORICAL_OPTIONS_UNAVAILABLE in repository.replay_entries[-1].rejection_reason_codes

