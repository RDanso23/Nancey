import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.enums import PaperSessionState
from app.services.realtime_event_brain import RealtimeEventBrain


class FakeScanner:
    def __init__(self) -> None:
        self.active = 0
        self.max_active = 0

    async def scan_symbol(self, symbol: str, risk_meter: int):
        del risk_meter
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        await asyncio.sleep(0.03)
        self.active -= 1
        return [SimpleNamespace(symbol=symbol, score=90, high_conviction_candidate=False)]


class FakeBroker:
    async def get_account(self):
        return SimpleNamespace()

    async def get_positions(self):
        return []


class FakeRisk:
    def snapshot(self, *args, **kwargs):
        return SimpleNamespace(score=20)

    def approve_trade(self, *args, **kwargs):
        return SimpleNamespace(approved=True)


class FakeFastPaperSession:
    def __init__(self) -> None:
        self.status = SimpleNamespace(
            trades_today=0,
            loop_interval_seconds=5.0,
            state=PaperSessionState.RUNNING,
        )
        self.scanner = FakeScanner()
        self.broker = FakeBroker()
        self.risk = FakeRisk()
        self.positions = {}
        self.active_commits = 0
        self.max_active_commits = 0

    async def tick(self):
        return {"action": "tick"}

    async def get_status(self):
        return SimpleNamespace(
            state=PaperSessionState.RUNNING,
            market_session=SimpleNamespace(orders_allowed=True),
        )

    async def _consider_entry(self, opportunity):
        self.active_commits += 1
        self.max_active_commits = max(self.max_active_commits, self.active_commits)
        await asyncio.sleep(0.02)
        self.active_commits -= 1
        return {"action": "entered", "symbol": opportunity.symbol}


@pytest.mark.asyncio
async def test_symbol_analysis_runs_parallel_but_portfolio_commit_is_serialized():
    settings = Settings(
        alpaca_paper_api_key="paper-key",
        alpaca_paper_secret_key="paper-secret",
        nancy_parallel_scan_workers=4,
    )
    provider = AlpacaBasicProvider(settings)
    session = FakeFastPaperSession()
    brain = RealtimeEventBrain(settings, provider, session)  # type: ignore[arg-type]

    now = time.perf_counter()
    await asyncio.gather(
        brain._process_event({"symbol": "NVDA", "reason": "price_spike", "received_monotonic": now}),
        brain._process_event({"symbol": "AMD", "reason": "trade_spike", "received_monotonic": now}),
    )

    assert session.scanner.max_active >= 2
    assert session.max_active_commits == 1
    assert len(brain._latencies) == 2
    assert all(item["event_to_analysis_ms"] >= 0 for item in brain._latencies)
    assert all(item["event_to_risk_ms"] is not None for item in brain._latencies)
    assert all(item["event_to_order_ms"] is not None for item in brain._latencies)


def test_event_debounce_is_clamped_to_fast_reaction_window():
    settings = Settings(
        alpaca_paper_api_key="paper-key",
        alpaca_paper_secret_key="paper-secret",
        nancy_realtime_event_debounce_seconds=1.0,
    )
    provider = AlpacaBasicProvider(settings)
    session = FakeFastPaperSession()
    brain = RealtimeEventBrain(settings, provider, session)  # type: ignore[arg-type]
    start = datetime.now(tz=UTC)

    brain._emit_trigger("NVDA", "price_spike", start)
    brain._emit_trigger("NVDA", "trade_spike", start + timedelta(milliseconds=300))
    brain._emit_trigger("NVDA", "trade_spike", start + timedelta(milliseconds=550))

    assert brain._debounce_seconds == pytest.approx(0.5)
    assert brain.queue.qsize() == 2


def test_breaking_catalyst_has_priority_over_ordinary_event():
    settings = Settings(alpaca_paper_api_key="paper-key", alpaca_paper_secret_key="paper-secret")
    provider = AlpacaBasicProvider(settings)
    session = FakeFastPaperSession()
    brain = RealtimeEventBrain(settings, provider, session)  # type: ignore[arg-type]
    now = datetime.now(tz=UTC)

    brain._emit_trigger("AMD", "ordinary_scan", now)
    brain._emit_trigger("NVDA", "public_news_catalyst", now)

    priority, _sequence, event = brain.queue.get_nowait()
    assert priority == 0
    assert event["symbol"] == "NVDA"


def test_latency_instrumentation_has_all_required_stages():
    settings = Settings(alpaca_paper_api_key="paper-key", alpaca_paper_secret_key="paper-secret")
    provider = AlpacaBasicProvider(settings)
    session = FakeFastPaperSession()
    brain = RealtimeEventBrain(settings, provider, session)  # type: ignore[arg-type]
    received = time.perf_counter()
    analysis = received + 0.010
    risk = analysis + 0.005
    order = risk + 0.004

    brain._record_latency(
        {"symbol": "NVDA", "reason": "public_news_catalyst"},
        received,
        analysis,
        risk,
        order,
        "entered",
    )
    sample = brain._latencies[-1]
    assert sample["event_to_analysis_ms"] == pytest.approx(10.0, abs=0.2)
    assert sample["analysis_to_risk_ms"] == pytest.approx(5.0, abs=0.2)
    assert sample["risk_to_order_ms"] == pytest.approx(4.0, abs=0.2)
    assert sample["event_to_order_ms"] == pytest.approx(19.0, abs=0.3)
