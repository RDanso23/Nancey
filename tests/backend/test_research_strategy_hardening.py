import asyncio
from datetime import UTC, datetime, timedelta

from app.adapters.broker.paper import PaperBroker
from app.domain.enums import SignalDirection
from app.domain.regime_filter import adaptive_stop_distance_pct, assess_entry_regime
from app.domain.schemas import Bar
from app.domain.strategies import StrategyRegistry
from app.services.scanner import DATA_DEPENDENT_STRATEGIES_WITHOUT_ADAPTER


class FakeBarsProvider:
    def __init__(self, bars):
        self.bars = bars

    async def get_bars(self, symbol, timeframe="1Min", limit=60):
        del symbol, timeframe
        return self.bars[-limit:]


def bars_with_drift(drift: float, count: int = 60):
    current = datetime(2026, 8, 17, 13, 30, tzinfo=UTC)
    price = 100.0
    result = []
    for idx in range(count):
        nxt = price * (1 + drift)
        result.append(
            Bar(
                symbol="SPY",
                timestamp=current + timedelta(minutes=idx),
                open=price,
                high=max(price, nxt) * 1.0005,
                low=min(price, nxt) * 0.9995,
                close=nxt,
                volume=100_000 + idx * 100,
            )
        )
        price = nxt
    return result


def test_exact_equity_keeps_subcent_internal_cash():
    broker = PaperBroker(starting_equity=2000)
    broker.account.cash = 2000.005
    rounded = asyncio.run(broker.get_account())
    assert rounded.equity == 2000.01
    assert broker.precise_equity() == 2000.005


def test_bearish_broad_market_blocks_new_long_entries():
    assessment = asyncio.run(
        assess_entry_regime(
            FakeBarsProvider(bars_with_drift(-0.0015)),
            direction=SignalDirection.LONG,
            opportunity_score=95,
            relative_volume=2.0,
        )
    )
    assert not assessment.allowed
    assert assessment.market_score <= 42


def test_adaptive_stop_is_bounded_and_volatility_sensitive():
    calm = adaptive_stop_distance_pct(bars_with_drift(0.0001), 100.0)
    active = adaptive_stop_distance_pct(bars_with_drift(0.002), 100.0)
    assert 0.008 <= calm <= 0.025
    assert 0.008 <= active <= 0.025
    assert active >= calm


def test_unavailable_catalyst_and_options_strategies_do_not_inflate_confirmation():
    expected = {
        "earnings-momentum",
        "catalyst-momentum",
        "news-momentum",
        "bullish-options-momentum",
        "bearish-options-momentum",
    }
    assert expected.issubset(DATA_DEPENDENT_STRATEGIES_WITHOUT_ADAPTER)
    registry = StrategyRegistry()
    assert registry.metrics["bearish-options-momentum"].enabled is True
