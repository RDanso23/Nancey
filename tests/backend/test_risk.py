from app.config import Settings
from app.domain.enums import InformationStatus, SignalDirection
from app.domain.risk import RiskManager
from app.domain.schemas import (
    AccountSnapshot,
    InformationProvenance,
    Opportunity,
    Position,
    Quote,
)


def opportunity(score: int = 82) -> Opportunity:
    return Opportunity(
        symbol="NVDA",
        direction=SignalDirection.LONG,
        score=score,
        trend_score=80,
        chart_score=75,
        catalyst_score=70,
        execution_score=90,
        risk_meter=20,
        strategy="momentum",
        thesis="test",
        quote=Quote(symbol="NVDA", bid=100, ask=100.2, last=100.1, volume=1_000_000, avg_volume=500_000),
        provenance=InformationProvenance(
            source="market_data",
            public_status=InformationStatus.PUBLIC,
            reliability=0.7,
        ),
    )


def test_risk_manager_blocks_after_max_daily_trades():
    settings = Settings(nancy_max_trades_per_day=4)
    manager = RiskManager(settings)
    account = AccountSnapshot(equity=2000, buying_power=2000, cash=2000)

    approval = manager.approve_trade(account, [], opportunity(), 0.04, trades_today=4)

    assert not approval.approved
    assert "Maximum trades/day reached" in approval.reasons


def test_risk_manager_detects_sector_concentration():
    settings = Settings()
    manager = RiskManager(settings)
    account = AccountSnapshot(equity=2000, buying_power=1000, cash=1000)
    positions = [
        Position(symbol="NVDA", qty=1, avg_entry_price=500, market_price=500, sector="Semiconductors"),
        Position(symbol="AMD", qty=4, avg_entry_price=120, market_price=120, sector="Semiconductors"),
    ]

    snapshot = manager.snapshot(account, positions)

    assert snapshot.concentration > 0
    assert "correlated" in snapshot.correlation_note
