from types import SimpleNamespace

import pytest

from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.enums import InformationStatus, SignalDirection
from app.domain.schemas import (
    AccountSnapshot,
    CompositeOpportunity,
    InformationProvenance,
    Quote,
)
from app.services.alpha_discovery import (
    DiscoveryAlphaBrain,
    DiscoveryRiskManager,
    EdgeStats,
    install_dynamic_universe,
)
from app.services.alpha_discovery_validation import WalkForwardDiscoveryAlphaBrain


def candidate(*, position_fraction: float = 0.12) -> CompositeOpportunity:
    quote = Quote(
        symbol="NVDA",
        bid=99.98,
        ask=100.02,
        last=100.0,
        volume=2_000_000,
        avg_volume=1_000_000,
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
        catalyst_score=0,
        execution_score=92,
        execution_quality_score=92,
        risk_meter=20,
        high_conviction_candidate=False,
        high_conviction_eligible=False,
        strategy="breakout, relative_strength, trend, vwap",
        thesis="test discovery setup",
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
        proposed_position_size=position_fraction,
        targets=[],
        expected_slippage=0.0,
        independent_confirmation_count=4,
        confirming_signals=[SimpleNamespace(score=90.0)],
        conflicting_signals=[],
    )


def add_outcomes(
    brain: DiscoveryAlphaBrain,
    *,
    fingerprint: str,
    strategy: str,
    count: int,
    outcome_r: float,
    mfe_r: float,
    mae_r: float,
    executed: bool = False,
) -> None:
    for _ in range(count):
        brain._record_discovery(
            fingerprint=fingerprint,
            strategy=strategy,
            outcome_r=outcome_r,
            mfe_r=mfe_r,
            mae_r=mae_r,
            weight=1.0,
            executed=executed,
        )


def test_profitable_deep_setup_promotes_to_champion() -> None:
    brain = DiscoveryAlphaBrain(Settings())
    add_outcomes(
        brain,
        fingerprint="winner",
        strategy="breakout",
        count=45,
        outcome_r=0.22,
        mfe_r=1.8,
        mae_r=-0.35,
        executed=True,
    )

    profile = brain.profile_for("winner", "breakout")

    assert profile.state == "champion"
    assert profile.expectancy_r > 0
    assert profile.profit_factor > 1.2
    assert profile.partial_r < profile.runner_r
    assert 0.55 <= profile.stop_fraction_r <= 1.0


@pytest.mark.parametrize(
    ("executed_samples", "expected_state"),
    [(0, "watch"), (2, "watch"), (3, "challenger"), (9, "challenger"), (10, "champion")],
)
def test_setup_promotion_requires_executed_evidence(
    executed_samples: int, expected_state: str
) -> None:
    brain = DiscoveryAlphaBrain(Settings())
    for executed, count in ((True, executed_samples), (False, 45 - executed_samples)):
        add_outcomes(
            brain,
            fingerprint="mixed-evidence",
            strategy="breakout",
            count=count,
            outcome_r=0.22,
            mfe_r=1.8,
            mae_r=-0.35,
            executed=executed,
        )

    profile = brain.profile_for("mixed-evidence", "breakout")

    assert profile.sample_size == 45
    assert profile.executed_samples == executed_samples
    assert profile.shadow_samples == 45 - executed_samples
    assert profile.state == expected_state


def test_mature_negative_setup_is_disabled() -> None:
    brain = DiscoveryAlphaBrain(Settings())
    add_outcomes(
        brain,
        fingerprint="loser",
        strategy="momentum",
        count=25,
        outcome_r=-0.20,
        mfe_r=0.15,
        mae_r=-0.8,
    )

    profile = brain.profile_for("loser", "momentum")

    assert profile.state == "disabled"
    assert profile.expectancy_r < 0


def test_executed_evidence_is_weighted_more_than_shadow_without_faking_counts() -> None:
    stats = EdgeStats()
    stats.add(
        outcome_r=1.0,
        mfe_r=1.5,
        mae_r=-0.2,
        weight=1.0,
        executed=False,
    )
    stats.add(
        outcome_r=-1.0,
        mfe_r=0.2,
        mae_r=-1.0,
        weight=4.0,
        executed=True,
    )

    assert stats.sample_size == 2
    assert stats.executed_samples == 1
    assert stats.shadow_samples == 1
    assert stats.expectancy_r < 0


def test_promotion_gate_requires_real_executed_depth_not_only_shadow_data() -> None:
    brain = DiscoveryAlphaBrain(Settings())
    for index in range(600):
        brain.record_shadow_outcome_extended(
            observation_id=f"obs-{index}",
            fingerprint="strong-shadow",
            strategy="breakout",
            outcome_r=0.2,
            mfe_r=1.5,
            mae_r=-0.3,
        )

    gate = brain.promotion_gate()

    assert gate["paper_edge_validated"] is False
    assert gate["checks"]["executed_trades"] is False
    assert gate["checks"]["shadow_research_depth"] is True


def test_discovery_risk_manager_only_shrinks_existing_hard_position_cap() -> None:
    settings = Settings()
    risk = DiscoveryRiskManager(settings)
    opportunity = candidate(position_fraction=0.12)
    account = AccountSnapshot(
        equity=2000.0,
        cash=2000.0,
        buying_power=2000.0,
    )

    approval = risk.approve_trade(
        account,
        [],
        opportunity,
        stop_distance_pct=0.02,
        trades_today=0,
    )

    assert approval.approved is True
    assert approval.max_position_value <= 240.0
    assert approval.max_position_value <= account.equity * settings.nancy_max_position_concentration_pct


def test_profit_policy_is_aggressive_without_a_forced_income_floor() -> None:
    brain = DiscoveryAlphaBrain(Settings())
    status = brain.status(AccountSnapshot())
    policy = status["discovery"]["profit_policy"]

    assert policy["monthly_stretch_target_usd"] == 1000.0
    assert policy["weekly_stretch_target_usd"] == 250.0
    assert policy["upside_cap_usd"] is None
    assert "never force trades" in policy["policy"]


def test_frozen_walk_forward_brain_cannot_learn_from_holdout_shadow_outcomes() -> None:
    brain = WalkForwardDiscoveryAlphaBrain(Settings())
    brain.freeze_learning()

    recorded = brain.record_shadow_outcome_extended(
        observation_id="future-holdout",
        fingerprint="setup",
        strategy="breakout",
        outcome_r=1.0,
        mfe_r=2.0,
        mae_r=-0.2,
    )

    assert recorded is False
    assert brain.shadow_outcomes_recorded == 0
    assert brain.discovery_global.sample_size == 0
    assert brain.status()["discovery"]["learning_frozen"] is True


@pytest.mark.asyncio
async def test_dynamic_universe_falls_back_to_curated_liquid_symbols_without_credentials() -> None:
    settings = Settings(alpaca_paper_api_key=None, alpaca_paper_secret_key=None)
    provider = AlpacaBasicProvider(settings)
    install_dynamic_universe(provider, settings)

    symbols = await provider.list_tradable_symbols()

    assert symbols[:2] == ["SPY", "QQQ"]
    assert "NVDA" in symbols
    assert len(symbols) <= 30
