import asyncio
from datetime import timedelta

import pytest

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.base import MarketDataProvider
from app.config import Settings
from app.domain.enums import (
    InformationStatus,
    MarketDataMode,
    OrderSide,
    OrderStatus,
    OrderType,
    SignalDirection,
)
from app.domain.risk import RiskManager
from app.domain.schemas import (
    AccountSnapshot,
    Bar,
    DataCapability,
    InformationProvenance,
    Opportunity,
    Order,
    Quote,
    utc_now,
)
from app.services.scanner import build_default_scanner


class ConcurrentMarketDataProvider(MarketDataProvider):
    def __init__(self) -> None:
        self.active_quote_calls = 0
        self.max_active_quote_calls = 0
        self.symbols = ["AAPL", "MSFT", "NVDA", "TSLA"]

    async def capability(self) -> DataCapability:
        return DataCapability(mode=MarketDataMode.BASIC)

    async def entitlement_test(self) -> DataCapability:
        return await self.capability()

    async def list_tradable_symbols(self) -> list[str]:
        return self.symbols

    async def get_quote(self, symbol: str) -> Quote:
        self.active_quote_calls += 1
        self.max_active_quote_calls = max(
            self.max_active_quote_calls,
            self.active_quote_calls,
        )
        await asyncio.sleep(0.03)
        self.active_quote_calls -= 1
        return Quote(
            symbol=symbol,
            bid=99.9,
            ask=100.1,
            last=100.0,
            volume=1_000_000,
            avg_volume=500_000,
        )

    async def get_bars(
        self,
        symbol: str,
        timeframe: str = "1Min",
        limit: int = 60,
    ) -> list[Bar]:
        del timeframe
        now = utc_now()
        return [
            Bar(
                symbol=symbol,
                timestamp=now - timedelta(minutes=limit - index),
                open=99.0 + index * 0.02,
                high=100.0 + index * 0.02,
                low=98.5 + index * 0.02,
                close=99.5 + index * 0.02,
                volume=250_000 + index * 1_000,
            )
            for index in range(limit)
        ]


class BulkQuoteMarketDataProvider(ConcurrentMarketDataProvider):
    def __init__(self) -> None:
        super().__init__()
        self.bulk_quote_calls = 0
        self.single_quote_calls = 0

    async def get_quotes_bulk(self, symbols: list[str]) -> dict[str, Quote]:
        self.bulk_quote_calls += 1
        return {
            symbol: Quote(
                symbol=symbol,
                bid=99.9,
                ask=100.1,
                last=100.0,
                volume=1_000_000,
                avg_volume=500_000,
            )
            for symbol in symbols
        }

    async def get_quote(self, symbol: str) -> Quote:
        self.single_quote_calls += 1
        return await super().get_quote(symbol)


@pytest.mark.asyncio
async def test_parallel_scanner_analyzes_multiple_symbols_at_once():
    provider = ConcurrentMarketDataProvider()
    settings = Settings(
        nancy_parallel_scan_workers=4,
        nancy_symbol_analysis_timeout_seconds=2.0,
    )
    scanner = build_default_scanner(provider, settings)

    _, symbols_scanned = await scanner.scan_raw(
        AccountSnapshot(),
        [],
        risk_meter=10,
        limit=4,
    )

    assert symbols_scanned == 4
    assert provider.max_active_quote_calls >= 2


@pytest.mark.asyncio
async def test_parallel_scanner_uses_one_bulk_quote_snapshot_when_available():
    provider = BulkQuoteMarketDataProvider()
    scanner = build_default_scanner(
        provider,
        Settings(nancy_parallel_scan_workers=4),
    )

    _, symbols_scanned = await scanner.scan_raw(
        AccountSnapshot(),
        [],
        risk_meter=10,
        limit=4,
    )

    assert symbols_scanned == 4
    assert provider.bulk_quote_calls == 1
    assert provider.single_quote_calls == 0


@pytest.mark.asyncio
async def test_atomic_paper_order_gate_never_overspends_shared_buying_power():
    broker = PaperBroker(
        starting_equity=1_000,
        slippage_bps=0,
        max_fill_participation=1.0,
    )
    for symbol in ("AAPL", "MSFT"):
        broker.set_quote(
            Quote(
                symbol=symbol,
                bid=100,
                ask=100,
                last=100,
                volume=1_000_000,
                avg_volume=500_000,
            )
        )

    first, second = await asyncio.gather(
        broker.submit_order(
            Order(symbol="AAPL", side=OrderSide.BUY, qty=8, order_type=OrderType.MARKET)
        ),
        broker.submit_order(
            Order(symbol="MSFT", side=OrderSide.BUY, qty=8, order_type=OrderType.MARKET)
        ),
    )

    account = await broker.get_account()
    positions = await broker.get_positions()
    total_cost = sum(position.qty * position.avg_entry_price for position in positions)

    assert first.status in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED}
    assert second.status in {
        OrderStatus.FILLED,
        OrderStatus.PARTIALLY_FILLED,
        OrderStatus.REJECTED,
    }
    assert account.cash >= 0
    assert total_cost <= 1_000.01


def exceptional_opportunity() -> Opportunity:
    return Opportunity(
        symbol="NVDA",
        direction=SignalDirection.LONG,
        score=99,
        trend_score=98,
        chart_score=94,
        catalyst_score=90,
        execution_score=97,
        risk_meter=10,
        high_conviction_candidate=True,
        strategy="momentum_breakout",
        thesis="Independent high-conviction confirmations",
        quote=Quote(
            symbol="NVDA",
            bid=100,
            ask=100.1,
            last=100,
            volume=2_000_000,
            avg_volume=500_000,
        ),
        provenance=InformationProvenance(
            source="verified_public_market_data",
            public_status=InformationStatus.PUBLIC,
            verification_status="verified",
            reliability=0.95,
        ),
    )


def test_trade_five_requires_modeled_profit_of_at_least_500():
    manager = RiskManager(Settings(nancy_max_trades_per_day=6))

    small = manager.approve_trade(
        AccountSnapshot(equity=2_000, buying_power=2_000, cash=2_000),
        [],
        exceptional_opportunity(),
        stop_distance_pct=0.035,
        trades_today=4,
    )
    large = manager.approve_trade(
        AccountSnapshot(equity=20_000, buying_power=20_000, cash=20_000),
        [],
        exceptional_opportunity(),
        stop_distance_pct=0.035,
        trades_today=4,
    )

    assert not small.approved
    assert any("projected profit below $500" in reason for reason in small.reasons)
    assert large.approved
    assert any("Exceptional post-cap trade gate passed" in reason for reason in large.approval_reasons)


def test_absolute_daily_trade_cap_cannot_be_overridden():
    settings = Settings(nancy_normal_trades_per_day=4, nancy_max_trades_per_day=6)
    manager = RiskManager(settings)
    approval = manager.approve_trade(
        AccountSnapshot(equity=20_000, buying_power=20_000, cash=20_000),
        [],
        exceptional_opportunity(),
        stop_distance_pct=0.035,
        trades_today=6,
    )

    assert not approval.approved
    assert "Maximum trades/day reached" in approval.reasons
