from datetime import UTC, datetime, timedelta

import pytest

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.enums import DrawdownMode, InformationStatus, SignalDirection
from app.domain.risk import RiskManager
from app.domain.schemas import (
    AccountSnapshot,
    CompositeOpportunity,
    DataFreshness,
    InformationProvenance,
    Position,
    Quote,
)
from app.services.paper_session import UNSUPPORTED_PAPER_DIRECTIONS


def strong_opportunity(*, score: int = 99) -> CompositeOpportunity:
    now = datetime.now(tz=UTC)
    quote = Quote(
        symbol="AAPL",
        bid=99.9,
        ask=100.0,
        last=99.95,
        volume=2_000_000,
        avg_volume=1_000_000,
        timestamp=now,
    )
    return CompositeOpportunity(
        symbol="AAPL",
        ticker="AAPL",
        direction=SignalDirection.LONG,
        score=score,
        composite_opportunity_score=score,
        opportunity_score=score,
        trend_score=99,
        chart_score=99,
        catalyst_score=80,
        execution_score=99,
        risk_meter=10,
        high_conviction_candidate=False,
        strategy="trend",
        thesis="test",
        quote=quote,
        provenance=InformationProvenance(
            source="test",
            public_status=InformationStatus.PUBLIC,
            verification_status="verified_public",
            reliability=1.0,
        ),
        volume_liquidity_score=99,
        volatility_score=80,
        independent_confirmation_count=4,
        reward_risk=2.0,
        data_freshness=DataFreshness(
            source_timestamp=now,
            received_timestamp=now,
            age_seconds=0,
            stale_threshold_seconds=30,
            stale=False,
        ),
    )


@pytest.mark.asyncio
async def test_real_paper_market_data_fails_closed_without_credentials():
    provider = AlpacaBasicProvider(
        Settings(nancy_paper_market_data_source="alpaca")
    )

    with pytest.raises(RuntimeError, match="demo fallback is disabled"):
        await provider.get_quote("SPY")


@pytest.mark.asyncio
async def test_explicit_demo_market_data_still_works_without_credentials():
    provider = AlpacaBasicProvider(Settings(nancy_paper_market_data_source="demo"))

    quote = await provider.get_quote("SPY")
    bars = await provider.get_bars("SPY", limit=3)

    assert quote.last > 0
    assert len(bars) == 3


@pytest.mark.asyncio
async def test_paper_broker_tracks_day_week_month_from_separate_baselines():
    now = [datetime(2026, 8, 17, 14, 0, tzinfo=UTC)]
    broker = PaperBroker(starting_equity=2000, now_provider=lambda: now[0])

    broker.account.cash = 2100
    account = await broker.get_account()
    assert account.day_pnl == 100
    assert account.week_pnl == 100
    assert account.month_pnl == 100

    now[0] += timedelta(days=1)
    account = await broker.get_account()
    assert account.day_pnl == 0
    assert account.week_pnl == 100
    assert account.month_pnl == 100

    now[0] += timedelta(days=7)
    account = await broker.get_account()
    assert account.day_pnl == 0
    assert account.week_pnl == 0
    assert account.month_pnl == 100


@pytest.mark.asyncio
async def test_broker_snapshot_restore_preserves_cash_and_does_not_double_count_positions():
    broker = PaperBroker(starting_equity=2000)
    broker.account.cash = 1400
    broker.positions["AAPL"] = Position(
        symbol="AAPL",
        qty=6,
        avg_entry_price=100,
        market_price=100,
    )
    snapshot = broker.snapshot_state()

    restored = PaperBroker(starting_equity=2000)
    restored.restore_state(snapshot)
    account = await restored.get_account()

    assert account.cash == 1400
    assert account.equity == 2000
    assert restored.positions["AAPL"].qty == 6


def test_unsupported_paper_directions_include_options_and_short_stock():
    assert SignalDirection.SHORT in UNSUPPORTED_PAPER_DIRECTIONS
    assert SignalDirection.LONG_CALL in UNSUPPORTED_PAPER_DIRECTIONS
    assert SignalDirection.LONG_PUT in UNSUPPORTED_PAPER_DIRECTIONS
    assert SignalDirection.DEBIT_CALL_SPREAD in UNSUPPORTED_PAPER_DIRECTIONS
    assert SignalDirection.DEBIT_PUT_SPREAD in UNSUPPORTED_PAPER_DIRECTIONS


def test_risk_concentration_uses_largest_position_and_sector_uses_dollars():
    settings = Settings(nancy_max_simultaneous_positions=10)
    risk = RiskManager(settings)
    account = AccountSnapshot(equity=2000, buying_power=1000, cash=1000)
    positions = [
        Position(symbol="AAPL", qty=2, avg_entry_price=100, market_price=100, sector="Technology"),
        Position(symbol="MSFT", qty=2, avg_entry_price=100, market_price=100, sector="Technology"),
        Position(symbol="TSLA", qty=1, avg_entry_price=100, market_price=100, sector="Consumer Discretionary"),
    ]

    snapshot = risk.snapshot(account, positions)

    assert snapshot.concentration == 0.10
    assert "sector" not in snapshot.correlation_note.lower() or "material" not in snapshot.correlation_note.lower()


def test_high_conviction_missing_confirmation_count_fails_closed():
    risk = RiskManager(Settings())
    opportunity = strong_opportunity()
    opportunity.high_conviction_candidate = True
    opportunity.independent_confirmation_count = 0
    account = AccountSnapshot(equity=2000, buying_power=2000, cash=2000)

    approval = risk.approve_trade(account, [], opportunity, 0.035)

    assert approval.approved is False
    assert "High-Conviction evidence requirements failed" in approval.reasons


def test_weekly_and_monthly_hard_losses_force_emergency_drawdown_mode():
    settings = Settings()
    risk = RiskManager(settings)

    weekly = AccountSnapshot(equity=1700, week_pnl=-300)
    monthly = AccountSnapshot(equity=1600, month_pnl=-400)

    assert risk.drawdown_mode(weekly) == DrawdownMode.EMERGENCY_HALT
    assert risk.drawdown_mode(monthly) == DrawdownMode.EMERGENCY_HALT


def test_exceptional_trade_override_does_not_claim_500_reward_when_account_cannot_support_it():
    settings = Settings(
        nancy_max_trades_per_day=4,
        nancy_exceptional_max_trades_per_day=8,
        nancy_exceptional_trade_min_expected_reward=500,
        nancy_max_position_concentration_pct=0.90,
        nancy_max_portfolio_exposure_pct=0.90,
    )
    risk = RiskManager(settings)
    account = AccountSnapshot(equity=2000, buying_power=2000, cash=2000)
    opportunity = strong_opportunity()

    approval = risk.approve_trade(
        account,
        [],
        opportunity,
        stop_distance_pct=0.04,
        trades_today=4,
    )

    assert approval.approved is False
    assert any("exceptional override requires" in reason.lower() for reason in approval.reasons)


def test_pyramid_is_capped_by_existing_position_and_portfolio_limits():
    settings = Settings(
        nancy_max_simultaneous_positions=10,
        nancy_max_position_concentration_pct=0.38,
        nancy_max_portfolio_exposure_pct=0.90,
        nancy_max_sector_exposure_pct=0.55,
    )
    risk = RiskManager(settings)
    account = AccountSnapshot(equity=2000, buying_power=1000, cash=1000)
    positions = [
        Position(
            symbol="AAPL",
            qty=7,
            avg_entry_price=100,
            market_price=100,
            sector="Technology",
        )
    ]

    approved, allowed, reasons = risk.approve_pyramid(
        account,
        positions,
        "AAPL",
        proposed_value=500,
    )

    assert approved is True
    assert allowed == 60.0
    assert reasons == []
