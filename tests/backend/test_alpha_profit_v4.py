from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.domain.enums import InformationStatus, SignalDirection
from app.domain.schemas import (
    AccountSnapshot,
    Bar,
    CompositeOpportunity,
    InformationProvenance,
    Quote,
)
from app.services.after_hours_lab import AfterHoursAlphaLab
from app.services.alpha_brain import AlphaAssessment
from app.services.alpha_profit_v4 import AlphaProfitV4Brain, AlphaProfitV4RiskManager


def candidate() -> CompositeOpportunity:
    quote = Quote(
        symbol="NVDA",
        bid=99.98,
        ask=100.02,
        last=100.0,
        volume=2_000_000,
        avg_volume=1_000_000,
        timestamp=datetime(2026, 8, 17, 15, 0, tzinfo=UTC),
    )
    return CompositeOpportunity.model_construct(
        symbol="NVDA",
        ticker="NVDA",
        direction=SignalDirection.LONG,
        score=92,
        composite_opportunity_score=92,
        opportunity_score=92,
        trend_score=88,
        chart_score=84,
        catalyst_score=70,
        execution_score=92,
        execution_quality_score=92,
        risk_meter=20,
        high_conviction_candidate=False,
        high_conviction_eligible=False,
        strategy="breakout",
        thesis="V4 test setup",
        quote=quote,
        provenance=InformationProvenance(
            source="test",
            public_status=InformationStatus.PUBLIC,
            verification_status="test",
            reliability=1.0,
        ),
        trend_regime="bullish",
        stop=98.0,
        proposed_entry=100.02,
        proposed_position_size=0.38,
        targets=[103.0, 106.0],
        expected_slippage=0.0,
        independent_confirmation_count=4,
        confirming_signals=[SimpleNamespace(score=90.0)],
        conflicting_signals=[],
        support=98.0,
        resistance=99.8,
        vwap=99.7,
    )


def assessment(*, fingerprint: str = "champion") -> AlphaAssessment:
    return AlphaAssessment(
        symbol="NVDA",
        fingerprint=fingerprint,
        allowed=True,
        entry_price=100.02,
        stop_price=98.0,
        partial_target_price=103.05,
        runner_target_price=106.08,
        stop_distance_pct=0.0202,
        win_probability=0.60,
        expected_value_r=0.40,
        transaction_cost_r=0.02,
        setup_sample_size=45,
        setup_expectancy_r=0.30,
        catalyst_aligned_score=70,
        catalyst_adverse_score=0,
        reason="test",
    )


def add_champion_evidence(brain: AlphaProfitV4Brain, count: int = 45) -> None:
    for _ in range(count):
        brain._record_discovery(
            fingerprint="champion",
            strategy="breakout",
            outcome_r=0.30,
            mfe_r=1.8,
            mae_r=-0.25,
            weight=4.0,
            executed=True,
            holding_minutes=45.0,
        )


def test_offline_research_cannot_promote_or_fake_executed_trade_evidence() -> None:
    brain = AlphaProfitV4Brain(Settings())
    for index in range(100):
        brain.record_offline_research(
            observation_id=f"offline-{index}",
            fingerprint="offline-winner",
            strategy="breakout",
            outcome_r=0.5,
            mfe_r=2.0,
            mae_r=-0.2,
        )

    live_profile = brain.profile_for("offline-winner", "breakout")
    offline_profile = brain.offline_profile_for("offline-winner", "breakout")
    gate = brain.promotion_gate()

    assert brain.offline_research_observations == 100
    assert offline_profile.sample_size == 100
    assert live_profile.sample_size == 0
    assert live_profile.state == "watch"
    assert gate["checks"]["executed_trades"] is False
    assert gate["paper_edge_validated"] is False


def test_v4_allows_extra_trade_only_for_proven_champion_edge() -> None:
    settings = Settings(nancy_v4_max_qualified_trades_per_day=8)
    brain = AlphaProfitV4Brain(settings)
    add_champion_evidence(brain)
    brain.last_assessments["NVDA"] = assessment()
    risk = AlphaProfitV4RiskManager(settings, brain)
    opportunity = candidate()
    account = AccountSnapshot(equity=2000.0, cash=2000.0, buying_power=2000.0)

    approval = risk.approve_trade(
        account,
        [],
        opportunity,
        stop_distance_pct=0.02,
        trades_today=6,
    )

    assert approval.approved is True
    assert brain.extended_trade_approvals == 1
    assert any("adaptive trade 7/8" in reason for reason in approval.approval_reasons)


def test_v4_does_not_extend_trade_budget_for_unproven_setup() -> None:
    settings = Settings(nancy_v4_max_qualified_trades_per_day=8)
    brain = AlphaProfitV4Brain(settings)
    brain.last_assessments["NVDA"] = assessment(fingerprint="unproven")
    risk = AlphaProfitV4RiskManager(settings, brain)
    account = AccountSnapshot(equity=2000.0, cash=2000.0, buying_power=2000.0)

    approval = risk.approve_trade(
        account,
        [],
        candidate(),
        stop_distance_pct=0.02,
        trades_today=6,
    )

    assert approval.approved is False
    assert brain.extended_trade_approvals == 0


def test_entry_quality_penalizes_chasing_far_above_vwap() -> None:
    brain = AlphaProfitV4Brain(Settings())
    opportunity = candidate()
    item = assessment()

    brain.features["NVDA"] = {
        "mom5": 0.004,
        "mom15": 0.008,
        "volume_accel": 1.5,
        "relative_strength_15m": 0.004,
        "vwap": 99.7,
        "support": 98.0,
        "resistance": 99.8,
    }
    clean = brain.entry_quality_score(opportunity, item)
    brain.features["NVDA"]["vwap"] = 90.0
    chase = brain.entry_quality_score(opportunity, item)

    assert clean > chase
    assert clean >= 60


class FakeRepository:
    async def list_journal(self, *args, **kwargs):
        return []


class FakeMarketData:
    def __init__(self, bars: list[Bar]):
        self.bars = bars

    async def list_tradable_symbols(self) -> list[str]:
        return ["NVDA"]

    async def get_bars(self, symbol: str, limit: int = 240) -> list[Bar]:
        assert symbol == "NVDA"
        return self.bars[-limit:]


def completed_bars() -> list[Bar]:
    start = datetime(2026, 8, 14, 14, 30, tzinfo=UTC)
    bars = []
    for index in range(160):
        close = 100.0 + index * 0.08
        bars.append(
            Bar(
                symbol="NVDA",
                timestamp=start + timedelta(minutes=index),
                open=close - 0.04,
                high=close + 0.08,
                low=close - 0.08,
                close=close,
                volume=20_000 + index * 250,
            )
        )
    return bars


@pytest.mark.asyncio
async def test_after_hours_lab_mines_completed_bars_without_orders() -> None:
    settings = Settings(
        nancy_v4_after_hours_enabled=True,
        nancy_v4_after_hours_symbol_limit=4,
        nancy_v4_after_hours_bars=160,
    )
    brain = AlphaProfitV4Brain(settings)
    runtime = SimpleNamespace(
        market_clock=SimpleNamespace(
            status=lambda: SimpleNamespace(orders_allowed=False, label="MARKET CLOSED")
        ),
        repository=FakeRepository(),
        market_data=FakeMarketData(completed_bars()),
        scanner=SimpleNamespace(),
    )
    lab = AfterHoursAlphaLab(settings=settings, runtime=runtime, alpha=brain)

    result = await lab.run_cycle()

    assert result["action"] == "after_hours_research_completed"
    assert result["orders_submitted"] == 0
    assert result["observations_added"] > 0
    assert brain.offline_research_observations > 0
    assert lab.status()["safety"]["offline_evidence_can_promote_champion_alone"] is False


@pytest.mark.asyncio
async def test_after_hours_lab_idles_when_orders_are_allowed() -> None:
    settings = Settings(nancy_v4_after_hours_enabled=True)
    brain = AlphaProfitV4Brain(settings)
    runtime = SimpleNamespace(
        market_clock=SimpleNamespace(
            status=lambda: SimpleNamespace(orders_allowed=True, label="REGULAR MARKET")
        ),
        repository=FakeRepository(),
        market_data=FakeMarketData(completed_bars()),
        scanner=SimpleNamespace(),
    )
    lab = AfterHoursAlphaLab(settings=settings, runtime=runtime, alpha=brain)

    result = await lab.run_cycle()

    assert result["action"] == "skipped"
    assert brain.offline_research_observations == 0
