from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.enums import InformationStatus, SignalDirection
from app.domain.risk import RiskManager
from app.domain.schemas import AccountSnapshot, InformationProvenance, Opportunity, Position, Quote


def opportunity(*, score=98, high=True, confirmations=4, confidence=100):
    item = Opportunity(
        symbol="MSFT", direction=SignalDirection.LONG, score=score, trend_score=97,
        chart_score=92, catalyst_score=90, execution_score=96, risk_meter=10,
        high_conviction_candidate=high, independent_confirmation_count=confirmations,
        strategy="momentum", thesis="test",
        quote=Quote(symbol="MSFT", bid=100, ask=100.1, last=100, volume=1_000_000, avg_volume=500_000),
        provenance=InformationProvenance(source="public", public_status=InformationStatus.PUBLIC, reliability=0.9),
    )
    object.__setattr__(item, "confidence", confidence)
    return item


def test_risk_snapshot_concentration_is_largest_position_not_total_exposure():
    manager = RiskManager(Settings())
    account = AccountSnapshot(equity=2000, buying_power=1000, cash=1000)
    positions = [
        Position(symbol="MSFT", qty=4, avg_entry_price=100, market_price=100, sector="Technology"),
        Position(symbol="TSLA", qty=3, avg_entry_price=100, market_price=100, sector="Consumer Discretionary"),
    ]
    snap = manager.snapshot(account, positions)
    assert snap.concentration == 0.2


def test_missing_hc_confirmations_fail_closed():
    manager = RiskManager(Settings())
    account = AccountSnapshot(equity=20_000, buying_power=20_000, cash=20_000)
    approval = manager.approve_trade(account, [], opportunity(confirmations=0), 0.04)
    assert not approval.approved
    assert "High-Conviction evidence requirements failed" in approval.reasons


def test_fifth_trade_needs_500_dollar_risk_adjusted_expected_reward():
    manager = RiskManager(Settings())
    small = AccountSnapshot(equity=2000, buying_power=2000, cash=2000)
    small_approval = manager.approve_trade(small, [], opportunity(), 0.04, trades_today=4)
    assert not small_approval.approved
    assert any("$500" in reason for reason in small_approval.reasons)

    large_settings = Settings(
        nancy_max_high_conviction_exposure_pct=1.0,
        nancy_max_portfolio_exposure_pct=1.0,
        nancy_max_sector_exposure_pct=1.0,
    )
    large_manager = RiskManager(large_settings)
    large = AccountSnapshot(equity=20_000, buying_power=20_000, cash=20_000)
    large_approval = large_manager.approve_trade(large, [], opportunity(), 0.04, trades_today=4)
    assert large_approval.approved
    assert any("Exceptional trade override passed" in reason for reason in large_approval.approval_reasons)


@pytest.mark.asyncio
async def test_configured_alpaca_failure_never_returns_demo_quote():
    settings = Settings(
        alpaca_paper_api_key=SecretStr("bad"),
        alpaca_paper_secret_key=SecretStr("bad"),
    )
    provider = AlpacaBasicProvider(settings)
    original = httpx.AsyncClient

    class FakeClient:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def get(self, *args, **kwargs):
            return httpx.Response(401, request=httpx.Request("GET", "https://data.alpaca.markets/test"))

    httpx.AsyncClient = FakeClient
    try:
        with pytest.raises(RuntimeError, match="demo fallback is disabled"):
            await provider.get_quote("SPY")
    finally:
        httpx.AsyncClient = original


@pytest.mark.asyncio
async def test_paper_broker_rolls_day_pnl_anchor():
    now = [datetime(2026, 8, 17, 14, tzinfo=UTC)]
    broker = PaperBroker(starting_equity=2000, now_provider=lambda: now[0])
    broker.account.cash = 2100
    account = await broker.get_account()
    assert account.day_pnl == 100
    now[0] += timedelta(days=1)
    account = await broker.get_account()
    assert account.day_pnl == 0
