
from app.config import Settings
from app.domain.composite import CompositeOpportunityEngine
from app.domain.enums import InformationStatus, SignalDirection
from app.domain.risk import RiskManager
from app.domain.schemas import AccountSnapshot, InformationProvenance, Opportunity, Quote


def raw(strategy: str) -> Opportunity:
    return Opportunity(
        symbol="MSFT",
        direction=SignalDirection.LONG,
        score=94,
        trend_score=92,
        chart_score=88,
        catalyst_score=0,
        execution_score=95,
        risk_meter=10,
        strategy=strategy,
        thesis=strategy,
        quote=Quote(symbol="MSFT", bid=100, ask=100.1, last=100.05, volume=1_000_000, avg_volume=500_000),
        provenance=InformationProvenance(source="test", public_status=InformationStatus.PUBLIC, reliability=0.9),
    )


def test_directional_indicators_count_as_one_independent_cluster():
    composite = CompositeOpportunityEngine().aggregate(
        [raw("momentum"), raw("trend-following"), raw("relative-strength")]
    )[0][0]
    assert composite.independent_confirmation_count == 1


def test_breakout_adds_a_second_independent_cluster():
    composite = CompositeOpportunityEngine().aggregate(
        [raw("momentum"), raw("trend-following"), raw("relative-strength"), raw("breakout")]
    )[0][0]
    assert composite.independent_confirmation_count == 2


def test_risk_manager_rejects_single_cluster_composite():
    composite = CompositeOpportunityEngine().aggregate(
        [raw("momentum"), raw("trend-following"), raw("relative-strength")]
    )[0][0]
    approval = RiskManager(Settings()).approve_trade(AccountSnapshot(equity=2000, cash=2000, buying_power=2000), [], composite, 0.02)
    assert not approval.approved
    assert "Insufficient independent confirmation clusters" in approval.reasons
