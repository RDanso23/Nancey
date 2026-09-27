import pytest

from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.risk import RiskManager
from app.domain.schemas import AccountSnapshot
from app.services.scanner import build_default_scanner


@pytest.mark.asyncio
async def test_scanner_returns_structured_opportunities():
    settings = Settings()
    provider = AlpacaBasicProvider(settings)
    scanner = build_default_scanner(provider)
    risk = RiskManager(settings).snapshot(AccountSnapshot(), [])

    opportunities = await scanner.scan(AccountSnapshot(), [], risk.score, limit=10)

    assert opportunities
    assert opportunities == sorted(opportunities, key=lambda item: item.score, reverse=True)
    assert all(item.provenance.possible_mnpi is False for item in opportunities)

