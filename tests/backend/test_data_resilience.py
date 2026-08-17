from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from app.adapters.market_data.http_resilience import AlpacaRequestGate
from app.adapters.market_data.news_streaming import AlpacaLiveNewsHub
from app.config import Settings
from app.domain.validation import DataQualityAuditor


@pytest.mark.asyncio
async def test_alpaca_request_gate_retries_429_without_demo_fallback():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "0"},
                json={"message": "rate limit exceeded"},
            )
        return httpx.Response(200, json={"ok": True})

    gate = AlpacaRequestGate()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await gate.get(client, "https://data.alpaca.markets/test", attempts=2)

    assert response.status_code == 200
    assert calls == 2


@pytest.mark.asyncio
async def test_live_news_hub_filters_symbol_and_future_timestamp():
    now = datetime(2026, 8, 17, 14, 30, tzinfo=UTC)
    hub = AlpacaLiveNewsHub(Settings(nancy_live_news_stream_enabled=False))
    await hub.start(["NVDA"])
    hub.ingest_messages(
        [
            {
                "T": "n",
                "id": 1,
                "headline": "NVDA raises guidance",
                "symbols": ["NVDA"],
                "created_at": (now - timedelta(minutes=2)).isoformat(),
            },
            {
                "T": "n",
                "id": 2,
                "headline": "Future NVDA headline",
                "symbols": ["NVDA"],
                "created_at": (now + timedelta(seconds=1)).isoformat(),
            },
            {
                "T": "n",
                "id": 3,
                "headline": "AAPL unrelated headline",
                "symbols": ["AAPL"],
                "created_at": (now - timedelta(minutes=1)).isoformat(),
            },
        ]
    )

    items = hub.items_for("NVDA", as_of=now, lookback_minutes=30)

    assert [item["id"] for item in items] == [1]


def test_data_quality_reports_verified_news_without_claiming_other_feeds():
    provider = SimpleNamespace(
        historical_data_source="alpaca_sip_real_1min_bars_real_execution_nbbo",
        options_data_available=False,
        limitations=["Real SIP bars and historical stock execution NBBO"],
    )
    evidence = SimpleNamespace(
        news_feed_verified=True,
        sec_feed_verified=False,
        macro_feed_verified=False,
        option_research_verified=True,
    )

    report = DataQualityAuditor().audit_day(
        provider,
        [],
        evidence_engine=evidence,
    )

    assert report.real_historical_data is True
    assert report.unavailable_news == 0
    assert report.unavailable_sec_filings == 1
    assert report.unavailable_macro == 1
    assert report.missing_option_chains == 1
    assert any("option contracts/bars" in note for note in report.notes)
