from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from app.adapters.broker.alpaca import AlpacaBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.bar_utils import resample_bars
from app.domain.composite import CompositeOpportunityEngine
from app.domain.enums import InformationStatus, OrderSide, OrderStatus, OrderType, SignalDirection
from app.domain.schemas import Bar, InformationProvenance, Opportunity, Order, Quote


def make_bars(count=10):
    start = datetime(2026, 1, 2, 14, 30, tzinfo=UTC)
    return [
        Bar(symbol="SPY", timestamp=start + timedelta(minutes=i), open=100+i, high=101+i, low=99+i, close=100.5+i, volume=100+i)
        for i in range(count)
    ]


def raw(strategy: str) -> Opportunity:
    return Opportunity(
        symbol="MSFT",
        direction=SignalDirection.LONG,
        score=90,
        trend_score=90,
        chart_score=80,
        catalyst_score=0,
        execution_score=90,
        risk_meter=10,
        strategy=strategy,
        thesis=strategy,
        quote=Quote(symbol="MSFT", bid=100, ask=100.1, last=100.05, volume=200, avg_volume=100),
        provenance=InformationProvenance(source="test", public_status=InformationStatus.PUBLIC, reliability=0.9),
    )


def test_resample_bars_uses_real_ohlcv_and_visible_last_timestamp():
    source = make_bars(10)
    five = resample_bars(source, 5)
    assert len(five) == 2
    assert five[0].open == source[0].open
    assert five[0].close == source[4].close
    assert five[0].high == max(item.high for item in source[:5])
    assert five[0].low == min(item.low for item in source[:5])
    assert five[0].volume == sum(item.volume for item in source[:5])
    assert five[0].timestamp == source[4].timestamp


def test_directional_cluster_score_is_capped_once():
    engine = CompositeOpportunityEngine()
    composite = engine.aggregate([raw("momentum"), raw("trend-following"), raw("relative-strength")])[0][0]
    contributions = composite.opportunity_score_breakdown.family_contributions
    assert "directional_trend" in contributions
    assert contributions["directional_trend"] <= 18.0
    assert "momentum" not in contributions
    assert "trend" not in contributions
    assert "relative_strength" not in contributions
    names = {component.name for component in composite.opportunity_score_breakdown.components}
    assert "directional_quality" in names
    assert "relative_strength" not in names


@pytest.mark.asyncio
async def test_alpaca_snapshot_uses_source_timestamp_and_real_volume(monkeypatch):
    source_time = "2026-08-17T13:30:01Z"
    async def handler(request):
        return httpx.Response(200, json={
            "latestQuote": {"bp": 99.9, "ap": 100.1, "t": source_time},
            "latestTrade": {"p": 100.0, "t": source_time},
            "minuteBar": {"c": 100.0, "v": 1234, "t": source_time},
            "dailyBar": {"v": 456789},
            "prevDailyBar": {"v": 400000},
        })
    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient
    class Client(original):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    settings = Settings(alpaca_paper_api_key=SecretStr("k"), alpaca_paper_secret_key=SecretStr("s"))
    quote = await AlpacaBasicProvider(settings).get_quote("SPY")
    assert quote.timestamp == datetime.fromisoformat(source_time)
    assert quote.volume == 456789
    assert quote.avg_volume == 400000
    assert quote.last == 100.0


def test_alpaca_broker_maps_active_and_terminal_statuses():
    broker = AlpacaBroker(Settings(alpaca_paper_api_key=SecretStr("k"), alpaca_paper_secret_key=SecretStr("s")))
    assert broker._status("new") == OrderStatus.ACCEPTED
    assert broker._status("partially_filled") == OrderStatus.PARTIALLY_FILLED
    assert broker._status("filled") == OrderStatus.FILLED
    assert broker._status("rejected") == OrderStatus.REJECTED


@pytest.mark.asyncio
async def test_alpaca_broker_sends_stop_limit_fields(monkeypatch):
    captured = {}
    async def handler(request):
        captured.update(__import__("json").loads(request.content.decode()))
        return httpx.Response(200, json={
            "id": "abc", "client_order_id": "cid", "symbol": "SPY", "side": "sell",
            "qty": "1", "filled_qty": "0", "status": "new",
            "limit_price": "99", "stop_price": "100",
        })
    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient
    class Client(original):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    broker = AlpacaBroker(Settings(alpaca_paper_api_key=SecretStr("k"), alpaca_paper_secret_key=SecretStr("s")))
    order = Order(client_order_id="cid", symbol="SPY", side=OrderSide.SELL, qty=1, order_type=OrderType.STOP_LIMIT, limit_price=99, stop_price=100)
    result = await broker.submit_order(order)
    assert captured["type"] == "stop_limit"
    assert captured["limit_price"] == "99.0"
    assert captured["stop_price"] == "100.0"
    assert result.status == OrderStatus.ACCEPTED
