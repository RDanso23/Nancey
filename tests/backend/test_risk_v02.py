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


def make_opportunity(
    symbol: str = "MSFT",
    score: int = 90,
    trend: int = 88,
    chart: int = 86,
    catalyst: int = 80,
    execution: int = 95,
    high_conviction: bool = False,
    confirmations: int = 4,
) -> Opportunity:
    return Opportunity(
        symbol=symbol,
        direction=SignalDirection.LONG,
        score=score,
        trend_score=trend,
        chart_score=chart,
        catalyst_score=catalyst,
        execution_score=execution,
        risk_meter=10,
        high_conviction_candidate=high_conviction,
        independent_confirmation_count=confirmations,
        strategy="momentum",
        thesis="test",
        quote=Quote(symbol=symbol, bid=100, ask=100.1, last=100, volume=1_000_000, avg_volume=500_000),
        provenance=InformationProvenance(source="public", public_status=InformationStatus.PUBLIC, reliability=0.9),
    )


def test_multiple_independent_positions_can_be_approved():
    manager = RiskManager(Settings())
    account = AccountSnapshot(equity=2000, buying_power=1000, cash=1000)
    positions = [
        Position(symbol="NVDA", qty=1, avg_entry_price=200, market_price=200, sector="Semiconductors"),
        Position(symbol="TSLA", qty=1, avg_entry_price=200, market_price=200, sector="Consumer Discretionary"),
    ]

    approval = manager.approve_trade(account, positions, make_opportunity("MSFT"), 0.04)

    assert approval.approved


def test_correlation_rejection_for_semiconductor_stack():
    manager = RiskManager(Settings(nancy_max_sector_exposure_pct=0.4))
    account = AccountSnapshot(equity=2000, buying_power=1500, cash=1500)
    positions = [
        Position(symbol="NVDA", qty=2, avg_entry_price=200, market_price=200, sector="Semiconductors"),
        Position(symbol="AVGO", qty=1, avg_entry_price=300, market_price=300, sector="Semiconductors"),
    ]

    approval = manager.approve_trade(account, positions, make_opportunity("AMD"), 0.04)

    assert not approval.approved
    assert "Sector/correlation exposure limit exceeded" in approval.reasons


def test_concentration_rejection_when_portfolio_exposure_is_full():
    manager = RiskManager(Settings(nancy_max_portfolio_exposure_pct=0.5))
    account = AccountSnapshot(equity=2000, buying_power=1000, cash=1000)
    positions = [Position(symbol="MSFT", qty=10, avg_entry_price=100, market_price=100, sector="Technology")]

    approval = manager.approve_trade(account, positions, make_opportunity("TSLA"), 0.04)

    assert not approval.approved
    assert "Maximum portfolio exposure reached" in approval.reasons


def test_daily_loss_halt_blocks_new_orders():
    manager = RiskManager(Settings(nancy_daily_hard_loss_pct=0.07))
    account = AccountSnapshot(equity=2000, buying_power=2000, cash=2000, day_pnl=-140)

    approval = manager.approve_trade(account, [], make_opportunity(), 0.04)

    assert not approval.approved
    assert "Daily hard-loss threshold reached" in approval.reasons


def test_drawdown_scaling_reduces_trade_size():
    settings = Settings(nancy_max_position_concentration_pct=1.0, nancy_max_portfolio_exposure_pct=10.0)
    manager = RiskManager(settings)
    normal = AccountSnapshot(equity=2000, buying_power=2000, cash=2000)
    caution = AccountSnapshot(equity=2000, buying_power=2000, cash=2000, day_pnl=-90)

    normal_approval = manager.approve_trade(normal, [], make_opportunity(), 0.10)
    caution_approval = manager.approve_trade(caution, [], make_opportunity(), 0.10)

    assert caution_approval.max_position_value < normal_approval.max_position_value


def test_high_conviction_gets_larger_bounded_capacity_than_normal():
    manager = RiskManager(Settings())
    account = AccountSnapshot(equity=2000, buying_power=2000, cash=2000)

    normal = manager.approve_trade(account, [], make_opportunity(), 0.04)
    high = manager.approve_trade(
        account,
        [],
        make_opportunity(score=98, trend=97, chart=92, catalyst=90, execution=96, high_conviction=True),
        0.04,
    )

    assert high.approved
    assert high.max_position_value > normal.max_position_value
    assert high.max_position_value <= account.equity * Settings().nancy_max_high_conviction_exposure_pct


def test_high_conviction_rejects_materially_weaker_evidence():
    manager = RiskManager(Settings())
    account = AccountSnapshot(equity=2000, buying_power=2000, cash=2000)

    approval = manager.approve_trade(
        account,
        [],
        make_opportunity(score=98, trend=82, chart=92, catalyst=90, execution=96, high_conviction=True),
        0.04,
    )

    assert not approval.approved
    assert "High-Conviction evidence requirements failed" in approval.reasons
