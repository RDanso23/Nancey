import asyncio
from types import SimpleNamespace

import pytest

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.enums import OrderSide, OrderType, PaperSessionState
from app.domain.schemas import Order, Quote
from app.services.alpha_brain import AlphaIntelligenceBrain
from app.services.alpha_realtime import AlphaRealtimeEventBrain
from app.services.realtime_event_brain import RealtimeEventBrain


class JournalBlockingSession:
    """Hold the fill-to-journal interval open to exercise shutdown ordering."""

    def __init__(self):
        self._tick_lock = asyncio.Lock()
        self.broker = PaperBroker(slippage_bps=0)
        self.broker.set_quote(
            Quote(symbol="NVDA", bid=99.98, ask=100.02, last=100, volume=1_000_000, avg_volume=500_000)
        )
        self.status = SimpleNamespace(
            state=PaperSessionState.RUNNING,
            trades_today=0,
            market_session=SimpleNamespace(orders_allowed=True),
        )
        self.positions = {}
        self.fill_done = asyncio.Event()
        self.allow_journal = asyncio.Event()
        self.journal = []
        self.risk = SimpleNamespace(snapshot=lambda *args: SimpleNamespace(score=20))
        self.candidate = SimpleNamespace(
            symbol="NVDA",
            score=92,
            confidence=0.9,
            strategy="test",
            high_conviction_candidate=False,
            independent_confirmation_count=4,
            execution_score=90,
            risk_meter=20,
        )
        self.scanner = SimpleNamespace(
            _analyze_symbol=self.analyze,
            _profit_quality_pass=lambda opportunity: True,
            composite_engine=SimpleNamespace(aggregate=lambda raw: ([self.candidate], [])),
        )

    async def analyze(self, *args):
        return [self.candidate]

    async def get_status(self):
        return self.status

    async def _fill_and_journal(self):
        assert self._tick_lock.locked()
        filled = await self.broker.submit_order(
            Order(symbol="NVDA", side=OrderSide.BUY, qty=1, order_type=OrderType.MARKET)
        )
        self.fill_done.set()
        await self.allow_journal.wait()
        self.journal.append(filled.id)
        return {"action": "entered"}

    async def tick(self):
        async with self._tick_lock:
            return await self._fill_and_journal()

    async def _consider_entry(self, opportunity):
        return await self._fill_and_journal()


def build_brain(session, *, alpha):
    settings = Settings(alpaca_paper_api_key=None, alpaca_paper_secret_key=None)
    provider = AlpacaBasicProvider(settings)
    if alpha:
        brain = AlphaRealtimeEventBrain(
            settings=settings,
            market_data=provider,
            paper_session=session,
            alpha=AlphaIntelligenceBrain(settings),
        )
    else:
        brain = RealtimeEventBrain(settings, provider, session)
    brain._running = True
    brain._install_serialized_tick()
    return brain


@pytest.mark.asyncio
@pytest.mark.parametrize("alpha", [False, True])
async def test_realtime_stop_finishes_fill_and_journal_before_cancel(alpha):
    session = JournalBlockingSession()
    brain = build_brain(session, alpha=alpha)
    brain.queue.put_nowait({"symbol": "NVDA", "reason": "test"})
    evaluator = asyncio.create_task(brain._event_loop())
    brain._event_task = evaluator
    await asyncio.wait_for(session.fill_done.wait(), timeout=1)

    stopped = asyncio.create_task(brain.stop())
    await asyncio.sleep(0)
    assert not stopped.done()
    assert not evaluator.cancelled()

    session.allow_journal.set()
    await asyncio.wait_for(stopped, timeout=1)

    orders = await session.broker.get_orders()
    assert session.journal == [orders[0].id]
    assert (await session.broker.get_positions())[0].qty == 1
    assert brain._event_task is None
    assert not brain._tick_wrapper_installed
    await asyncio.wait_for(brain.queue.join(), timeout=1)


@pytest.mark.asyncio
async def test_realtime_stop_preserves_scheduled_tick_and_rejects_waiting_event():
    session = JournalBlockingSession()
    brain = build_brain(session, alpha=False)
    scheduled = asyncio.create_task(session.tick())
    await asyncio.wait_for(session.fill_done.wait(), timeout=1)
    brain.queue.put_nowait({"symbol": "NVDA", "reason": "waiting-event"})
    brain._event_task = asyncio.create_task(brain._event_loop())
    await asyncio.sleep(0)

    stopped = asyncio.create_task(brain.stop())
    await asyncio.sleep(0)
    session.allow_journal.set()
    await asyncio.wait_for(asyncio.gather(scheduled, stopped), timeout=1)

    assert not scheduled.cancelled()
    assert len(await session.broker.get_orders()) == 1
    assert len(session.journal) == 1
    await asyncio.wait_for(brain.queue.join(), timeout=1)


@pytest.mark.asyncio
async def test_alpha_event_rechecks_paused_session_after_waiting_for_gate():
    session = JournalBlockingSession()
    brain = build_brain(session, alpha=True)
    await brain._tick_lock.acquire()
    evaluation = asyncio.create_task(brain._evaluate_event({"symbol": "NVDA"}))
    await asyncio.sleep(0)
    session.status.state = PaperSessionState.PAUSED
    brain._tick_lock.release()

    result = await asyncio.wait_for(evaluation, timeout=1)

    assert result["action"] == "rejected"
    assert result["reasons"] == ["Paper session is paused"]
    assert not await session.broker.get_orders()
    await brain.stop()


@pytest.mark.asyncio
async def test_alpha_event_rechecks_pause_after_analysis_before_entry():
    session = JournalBlockingSession()
    brain = build_brain(session, alpha=True)
    analysis_started, finish_analysis = asyncio.Event(), asyncio.Event()

    async def slow_analysis(*args):
        analysis_started.set()
        await finish_analysis.wait()
        return [session.candidate]

    session.scanner._analyze_symbol = slow_analysis
    evaluation = asyncio.create_task(brain._evaluate_event({"symbol": "NVDA"}))
    await asyncio.wait_for(analysis_started.wait(), timeout=1)
    session.status.state = PaperSessionState.PAUSED
    finish_analysis.set()

    result = await asyncio.wait_for(evaluation, timeout=1)

    assert result["action"] == "rejected"
    assert result["reasons"] == ["Paper session is paused"]
    assert not await session.broker.get_orders()
    await brain.stop()
