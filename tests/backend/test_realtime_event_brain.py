import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.chart import ChartIntelligenceEngine
from app.domain.composite import CompositeOpportunityEngine
from app.domain.enums import PaperSessionState
from app.domain.provenance import InformationProvenanceEngine
from app.domain.scoring import OpportunityScorer
from app.domain.strategies import StrategyRegistry
from app.domain.trend import TrendIntelligenceEngine
from app.services.realtime_event_brain import RealtimeEventBrain
from app.services.scanner import MarketScanner, build_default_scanner


class FakePaperSession:
    def __init__(self) -> None:
        self.active_ticks = 0
        self.max_active_ticks = 0
        self.tick_calls = 0

    async def tick(self) -> dict[str, object]:
        self.active_ticks += 1
        self.max_active_ticks = max(self.max_active_ticks, self.active_ticks)
        self.tick_calls += 1
        await asyncio.sleep(0.02)
        self.active_ticks -= 1
        return {"action": "tick"}

    async def get_status(self):
        return SimpleNamespace(
            state=PaperSessionState.RUNNING,
            market_session=SimpleNamespace(orders_allowed=True),
        )


@pytest.mark.asyncio
async def test_price_spike_updates_cache_and_emits_immediate_trigger():
    settings = Settings(
        alpaca_paper_api_key="paper-key",
        alpaca_paper_secret_key="paper-secret",
        nancy_realtime_spike_move_pct=0.004,
        nancy_realtime_spike_window_seconds=15,
        nancy_realtime_event_debounce_seconds=0.1,
    )
    provider = AlpacaBasicProvider(settings)
    session = FakePaperSession()
    brain = RealtimeEventBrain(settings, provider, session)  # type: ignore[arg-type]
    now = datetime.now(tz=UTC) - timedelta(seconds=3)

    await brain._handle_message(
        {"T": "q", "S": "NVDA", "bp": 99.95, "ap": 100.05, "t": now.isoformat()}
    )
    await brain._handle_message(
        {
            "T": "q",
            "S": "NVDA",
            "bp": 100.95,
            "ap": 101.05,
            "t": (now + timedelta(seconds=2)).isoformat(),
        }
    )

    quote = await provider.get_quote("NVDA")
    assert quote.last == pytest.approx(101.0)
    assert brain.queue.qsize() == 1
    trigger = brain.queue.get_nowait()
    assert trigger["symbol"] == "NVDA"
    assert trigger["reason"] == "price_spike"


@pytest.mark.asyncio
async def test_event_and_scheduled_ticks_share_one_serialized_gate():
    settings = Settings(
        alpaca_paper_api_key="paper-key",
        alpaca_paper_secret_key="paper-secret",
    )
    provider = AlpacaBasicProvider(settings)
    session = FakePaperSession()
    brain = RealtimeEventBrain(settings, provider, session)  # type: ignore[arg-type]
    brain._install_serialized_tick()

    await asyncio.gather(session.tick(), session.tick(), session.tick())

    assert session.tick_calls == 3
    assert session.max_active_ticks == 1
    await brain.stop()


def _evidence(score: float):
    return SimpleNamespace(score=score)


def _candidate(*, score: int, conflicts: list[float]):
    return SimpleNamespace(
        score=score,
        independent_confirmation_count=3,
        execution_score=88,
        risk_meter=20,
        confirming_signals=[_evidence(90), _evidence(88), _evidence(82)],
        conflicting_signals=[_evidence(value) for value in conflicts],
    )


def test_profit_objective_filters_weak_turbo_setups_without_forcing_trades():
    settings = Settings(
        nancy_profit_objective_enabled=True,
        nancy_turbo_min_entry_score=82,
        nancy_profit_quality_min_confirmations=2,
        nancy_profit_quality_min_execution_score=72,
        nancy_profit_quality_max_risk_meter=45,
        nancy_profit_quality_min_signal_consensus=0.67,
    )
    scanner = build_default_scanner(AlpacaBasicProvider(settings), settings)

    weak = _candidate(score=79, conflicts=[])
    strong = _candidate(score=90, conflicts=[])
    limited_disagreement = _candidate(score=90, conflicts=[40])
    split_signal = _candidate(score=95, conflicts=[70, 70])

    assert not scanner._profit_quality_pass(weak)
    assert scanner._profit_quality_pass(strong)
    assert scanner._profit_quality_pass(limited_disagreement)
    assert not scanner._profit_quality_pass(split_signal)


def test_scanner_inherits_provider_settings_when_not_explicitly_passed():
    settings = Settings(
        nancy_turbo_min_entry_score=76,
        nancy_profit_quality_min_signal_consensus=0.60,
    )
    provider = AlpacaBasicProvider(settings)
    scanner = MarketScanner(
        market_data=provider,
        strategies=StrategyRegistry(),
        trend_engine=TrendIntelligenceEngine(),
        chart_engine=ChartIntelligenceEngine(),
        scorer=OpportunityScorer(InformationProvenanceEngine()),
        composite_engine=CompositeOpportunityEngine(),
    )

    assert scanner.settings is settings
    assert scanner.settings.nancy_turbo_min_entry_score == 76
    assert scanner.settings.nancy_profit_quality_min_signal_consensus == 0.60
