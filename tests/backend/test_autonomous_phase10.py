import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.enums import JournalDecision, PaperSessionState, SignalDirection
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.performance import (
    completed_trade_ledger,
    reconcile_completed_trade_ledger,
)
from app.domain.schemas import Bar, PaperSessionStatus, Quote
from app.domain.strategy_guard import StrategyPerformanceGuard
from app.persistence.journal import AnalyticsEngine
from app.services.autonomy import AutonomousSupervisor
from app.services.market_clock import MarketClock
from app.services.paper_session import AutonomousPaperTrader
from app.services.scanner import build_default_scanner

NOW = datetime(2026, 10, 13, 14, 0, tzinfo=UTC)


class MemoryRepository:
    def __init__(self):
        self.saved = None
        self.entries = {}
        self.positions = {}
        self.curve = []

    async def create_session(self, equity):
        return PaperSessionStatus(session_id="test-session", starting_equity=equity)

    async def latest_session(self):
        return self.saved.model_copy(deep=True) if self.saved else None

    async def update_session(self, status, equity):
        self.saved = status.model_copy(deep=True)

    async def append_journal(self, entry):
        assert entry.id not in self.entries
        self.entries[entry.id] = entry.model_copy(deep=True)
        return entry

    async def update_journal(self, entry):
        self.entries[entry.id] = entry.model_copy(deep=True)

    async def list_journal(self, session_id=None, limit=10000):
        return list(self.entries.values())[-limit:]

    async def upsert_position(self, position, session_id):
        self.positions[position.symbol] = position.model_copy(deep=True)

    async def open_positions(self):
        return [p.model_copy(deep=True) for p in self.positions.values()]

    async def close_position(self, position):
        self.positions.pop(position.symbol, None)

    async def append_equity(self, session_id, point):
        self.curve.append(point)

    async def equity_curve(self, session_id=None):
        return self.curve

    async def save_eod_report(self, report):
        return report


class Feed(AlpacaBasicProvider):
    def __init__(self, settings, now=lambda: NOW):
        super().__init__(settings)
        self.now = now
        self.price = 100.0

    async def list_tradable_symbols(self):
        return ["MSFT", "JPM", "XOM", "WMT", "TSLA"]

    async def get_quote(self, symbol):
        return Quote(
            symbol=symbol,
            bid=self.price - 0.01,
            ask=self.price + 0.01,
            last=self.price,
            volume=3_000_000,
            avg_volume=500_000,
            timestamp=self.now(),
            source="alpaca",
        )

    async def get_quotes_bulk(self, symbols):
        return {symbol: await self.get_quote(symbol) for symbol in symbols}

    async def get_bars(self, symbol, timeframe="1Min", limit=60):
        return [
            Bar(
                symbol=symbol,
                timestamp=self.now() - timedelta(minutes=limit - i),
                open=95 + i * 0.08,
                high=95.03 + i * 0.08,
                low=94.98 + i * 0.08,
                close=95.02 + i * 0.08,
                volume=100_000 + i * 1000,
            )
            for i in range(limit)
        ]


class Clock:
    def __init__(self, settings, now=lambda: NOW):
        self.calendar = MarketClock(settings)
        self.now = now

    def status(self, now=None):
        return self.calendar.status(now or self.now())


def build(repository=None, background=False, now=lambda: NOW, **kwargs):
    settings = Settings(
        _env_file=None, nancy_paper_loop_interval_seconds=0.005, **kwargs
    )
    feed = Feed(settings, now)
    scanner = build_default_scanner(feed, settings)
    scanner.market_clock = Clock(settings, now)
    scanner.composite_engine.now_provider = now
    broker = PaperBroker(starting_equity=2000, slippage_bps=0, now_provider=now)
    trader = AutonomousPaperTrader(
        settings,
        broker,
        feed,
        scanner,
        RiskManager(settings),
        ExecutionIntelligenceEngine(),
        repository or MemoryRepository(),
        AnalyticsEngine(),
    )
    if not background:

        async def idle():
            return None

        trader._loop = idle
    return trader


from app.domain.risk import RiskManager


async def candidate(trader, symbol="MSFT"):
    opportunities = await trader.scanner.scan(
        await trader.broker.get_account(), [], 10, limit=10
    )
    assert opportunities, "Production scanner must detect the synthetic bullish setup"
    return next(item for item in opportunities if item.symbol == symbol)


@pytest.mark.asyncio
async def test_complete_unattended_production_paper_cycle():
    trader = build(background=True)
    await trader.start()
    for _ in range(100):
        if trader.positions:
            break
        await asyncio.sleep(0.01)
    assert trader.positions
    assert trader.status.trades_today <= 4
    trader.market_data.price = 115
    for _ in range(100):
        if any(
            entry.decision == JournalDecision.EXITED
            for entry in trader.repository.entries.values()
        ):
            break
        await asyncio.sleep(0.01)
    await trader.pause()
    assert any(
        entry.decision == JournalDecision.EXITED
        for entry in trader.repository.entries.values()
    )
    assert all(order.filled_qty > 0 for order in trader.broker.orders.values())
    await trader.stop(False)
    ledger = completed_trade_ledger(await trader.journal())
    account = await trader.broker.get_account()
    assert ledger
    assert reconcile_completed_trade_ledger(
        ledger, starting_equity=2000, ending_equity=account.equity
    ).reconciled
    assert sum(trade.net_pnl for trade in ledger) == pytest.approx(
        account.realized_pnl, abs=0.01
    )
    assert any(
        entry.trend_result
        and entry.chart_result
        and entry.scanner_context["raw_strategy_signals"]
        for entry in await trader.journal()
    )
    await trader.shutdown()


@pytest.mark.asyncio
async def test_parallel_entry_paths_enforce_daily_cap_and_independent_positions():
    trader = build(nancy_risk_profile="conservative")
    await trader.start()
    setup = await candidate(trader)
    results = await asyncio.gather(
        *(
            trader._consider_entry(
                setup.model_copy(
                    update={
                        "symbol": symbol,
                        "ticker": symbol,
                        "quote": setup.quote.model_copy(update={"symbol": symbol}),
                    }
                )
            )
            for symbol in ["MSFT", "JPM", "XOM", "WMT", "TSLA"] * 3
        )
    )
    assert (
        2 <= len(trader.positions) <= trader.settings.nancy_max_simultaneous_positions
    )
    assert trader.status.trades_today <= 4
    assert sum(result["action"] == "entered" for result in results) <= 4
    trader.status.trades_today = 4
    assert (await trader._consider_entry(setup))["action"] == "rejected"
    await trader.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault",
    ["future", "stale", "closed", "demo", "reduced", "paused", "halted", "short"],
)
async def test_no_execution_under_uncertain_or_unauthorized_conditions(fault):
    trader = build()
    await trader.start()
    setup = await candidate(trader)
    if fault in {"future", "stale"}:
        setup.quote.timestamp = NOW + timedelta(
            seconds=1 if fault == "future" else -100
        )
    elif fault == "closed":
        trader.scanner.market_clock = Clock(
            trader.settings, lambda: datetime(2026, 10, 11, tzinfo=UTC)
        )
    elif fault == "demo":
        trader.require_real_data = True
        setup.quote.source = "demo"
    elif fault == "reduced":
        trader.status.entry_blockers = ["User risk reduction active"]
    elif fault == "paused":
        await trader.pause()
    elif fault == "halted":
        await trader.emergency_halt("User emergency halt")
    elif fault == "short":
        setup.direction = SignalDirection.SHORT
    result = await trader._consider_entry(setup)
    assert result["action"] == "rejected"
    assert not trader.broker.orders
    assert not trader.positions
    await trader.shutdown()


@pytest.mark.asyncio
async def test_partial_exit_and_rejected_exit_retain_remaining_position_and_pnl():
    trader = build()
    await trader.start()
    await trader._consider_entry(await candidate(trader))
    managed = trader.positions["MSFT"]
    original_qty = managed.qty
    trader.broker.max_fill_participation = 0.0000004
    trader.broker.set_quote(await trader.market_data.get_quote("MSFT"))
    result = await trader._exit_position(managed, "test_partial")
    assert 0 < result.qty < original_qty
    assert managed.qty == original_qty - result.qty
    assert "MSFT" in trader.positions
    assert (await trader.journal())[0].decision == JournalDecision.MANAGED
    trader.broker.set_market_open(False)
    result = await trader._exit_position(managed, "test_rejected")
    assert result.action == "exit_unfilled"
    assert "MSFT" in trader.positions
    await trader.shutdown()


@pytest.mark.asyncio
async def test_restart_restores_cash_fills_counters_and_emergency_latch():
    repository = MemoryRepository()
    trader = build(repository)
    await trader.start()
    await trader._consider_entry(await candidate(trader))
    cash = trader.broker.account.cash
    await trader.emergency_halt("User emergency halt")
    restored = build(repository)
    await restored.reconcile_on_startup()
    assert restored.broker.account.cash == cash
    assert restored.status.trades_today == 1
    assert restored.positions["MSFT"].qty == trader.positions["MSFT"].qty
    assert restored.status.state == PaperSessionState.HALTED
    assert restored.status.halt_latched
    await restored.start()
    assert restored.status.state == PaperSessionState.HALTED
    await trader.shutdown()


@pytest.mark.asyncio
async def test_crash_after_saved_intent_halts_restart_without_duplicate_order():
    trader = build()
    await trader.start()

    async def failed_submit(order):
        raise RuntimeError("simulated crash")

    trader.broker.submit_order = failed_submit
    with pytest.raises(RuntimeError):
        await trader._consider_entry(await candidate(trader))
    assert (await trader.journal())[0].decision == JournalDecision.APPROVED
    restored = build(trader.repository)
    await restored.reconcile_on_startup()
    assert restored.status.state == PaperSessionState.HALTED
    assert not restored.broker.orders
    await trader.shutdown()


@pytest.mark.asyncio
async def test_daily_counter_and_pnl_reset_use_eastern_date():
    clock = [NOW]
    trader = build(now=lambda: clock[0])
    await trader.start()
    trader.status.trades_today = 4
    clock[0] = NOW + timedelta(days=1)
    await trader.tick()
    assert trader.status.trading_date == "2026-10-14"
    assert trader.status.trades_today <= 3
    await trader.shutdown()


@pytest.mark.asyncio
async def test_confirmed_winner_can_pyramid_with_new_evidence_and_bounded_risk():
    trader = build()
    await trader.start()
    await trader._consider_entry(await candidate(trader))
    managed = trader.positions["MSFT"]
    original_qty = managed.qty
    trader.market_data.price = 106
    trader.broker.set_quote(await trader.market_data.get_quote("MSFT"))
    managed.stop_price = managed.entry_price
    trader.broker.positions["MSFT"].stop_price = managed.stop_price
    result = await trader._pyramid(managed, 106)
    assert result.action == "pyramided_winner"
    assert managed.qty > original_qty
    assert trader.status.trades_today == 2
    assert managed.entry_price == pytest.approx(
        trader.broker.positions["MSFT"].avg_entry_price
    )
    await trader.stop(False)
    account = await trader.broker.get_account()
    assert reconcile_completed_trade_ledger(
        completed_trade_ledger(await trader.journal()),
        starting_equity=2000,
        ending_equity=account.equity,
    ).reconciled
    await trader.shutdown()


class ControlRepository:
    def __init__(self):
        self.payload = None
        self.events_log = []

    async def load(self):
        return self.payload

    async def save(self, payload):
        self.payload = payload

    async def event(self, *args, **kwargs):
        self.events_log.append(args)


def supervisor(trader, now):
    runtime = SimpleNamespace(
        settings=trader.settings,
        paper_session=trader,
        market_clock=Clock(trader.settings, now),
        system_blockers=[],
        repository=trader.repository,
    )
    return AutonomousSupervisor(runtime, ControlRepository(), now)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "now,expected",
    [
        (datetime(2026, 10, 11, 14, tzinfo=UTC), "stopped"),
        (datetime(2026, 12, 25, 14, tzinfo=UTC), "stopped"),
        (NOW, "running"),
    ],
)
async def test_exchange_schedule_weekends_holidays_and_regular_session(now, expected):
    trader = build(now=lambda: now)
    service = supervisor(trader, lambda: now)
    service.schedule.enabled = True
    await service.pulse()
    assert trader.status.state.value == expected
    await trader.shutdown()


@pytest.mark.asyncio
async def test_early_close_generates_report_before_exchange_close_and_no_restart():
    clock = [datetime(2026, 11, 27, 15, tzinfo=UTC)]
    trader = build(now=lambda: clock[0])
    service = supervisor(trader, lambda: clock[0])
    service.schedule.enabled = True
    await service.pulse()
    assert trader.status.state == PaperSessionState.RUNNING
    clock[0] = datetime(2026, 11, 27, 17, 55, tzinfo=UTC)
    await service.pulse()
    assert trader.status.state == PaperSessionState.STOPPED
    assert service.completed_date == "2026-11-27"
    await service.pulse()
    assert trader.status.state == PaperSessionState.STOPPED
    await trader.shutdown()


@pytest.mark.asyncio
async def test_supervisor_never_resumes_emergency_halt_and_recovers_transient_feed_safely():
    trader = build()
    service = supervisor(trader, lambda: NOW)
    service.schedule.enabled = True
    await trader.start()
    await trader.emergency_halt("User emergency halt")
    await service.pulse()
    assert (
        trader.status.halt_latched and trader.status.state == PaperSessionState.HALTED
    )
    await trader.resume()
    original = trader.broker.get_account

    async def disconnected():
        raise ConnectionError()

    trader.broker.get_account = disconnected
    await service.pulse()
    assert trader.status.state == PaperSessionState.PAUSED
    assert trader.status.entry_blockers
    trader.broker.get_account = original
    await service.pulse()
    assert trader.status.state == PaperSessionState.PAUSED
    assert not trader.status.entry_blockers
    await trader.shutdown()


def test_strategy_disable_requires_real_completed_paper_evidence_and_many_sessions():
    from app.domain.schemas import TradeJournalEntry

    entries = [
        TradeJournalEntry(
            ticker="MSFT",
            side="long",
            setup_type="momentum",
            decision="exited",
            timestamp=NOW + timedelta(days=i // 3),
            realized_pnl=-5,
            scanner_context={"mode": "paper", "data_source": "alpaca"},
        )
        for i in range(90)
    ]
    guard = StrategyPerformanceGuard(Settings(_env_file=None))
    guard.evaluate(entries[:20])
    assert not guard.disabled
    guard.evaluate(
        [
            entry.model_copy(
                update={
                    "scanner_context": {
                        "mode": "replay_practice",
                        "data_source": "demo",
                    }
                }
            )
            for entry in entries
        ]
    )
    assert not guard.disabled
    guard.evaluate(entries)
    assert "momentum" in guard.disabled
    assert guard.results[0]["p_value"] <= guard.results[0]["threshold"]


@pytest.mark.asyncio
async def test_competing_backend_cannot_acquire_execution_lease(tmp_path):
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.persistence.execution_lease import ExecutionLease

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'nancy.db'}")
    async with ExecutionLease(engine):
        with pytest.raises(RuntimeError, match="Another Nancy backend"):
            async with ExecutionLease(engine):
                pytest.fail("Two executors must never own the same account")
    async with ExecutionLease(engine):
        pass
    await engine.dispose()


@pytest.mark.asyncio
async def test_four_completed_trades_block_fifth_even_with_no_positions():
    trader = build()
    await trader.start()
    setup = await candidate(trader)
    for _ in range(4):
        assert (await trader._consider_entry(setup))["action"] == "entered"
        await trader._exit_position(trader.positions["MSFT"], "test_round_trip")
    before = len(trader.broker.orders)
    assert trader.status.trades_today == 4
    assert (await trader._consider_entry(setup))["action"] == "rejected"
    assert len(trader.broker.orders) == before
    await trader.shutdown()


@pytest.mark.asyncio
async def test_lost_execution_lease_cannot_send_order():
    trader = build()
    await trader.start()

    async def lost_lease():
        raise RuntimeError("Paper execution lease lost")

    trader.execution_check = lost_lease
    with pytest.raises(RuntimeError):
        await trader._consider_entry(await candidate(trader))
    assert trader.status.halt_latched
    assert not trader.broker.orders
    await trader.shutdown()


@pytest.mark.asyncio
async def test_paused_session_keeps_protective_position_management_active():
    trader = build()
    await trader.start()
    await trader._consider_entry(await candidate(trader))
    await trader.pause()
    trader.market_data.price = 95
    result = await trader.tick()
    assert result["action"] == "paused_management"
    assert not trader.positions
    assert trader.status.state == PaperSessionState.PAUSED
    assert trader.status.trades_today == 1
    await trader.shutdown()
