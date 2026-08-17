from datetime import UTC, date, datetime

import httpx
import pytest
from pydantic import SecretStr

from app.adapters.market_data.replay import HistoricalReplayProvider
from app.config import Settings


@pytest.mark.asyncio
async def test_alpaca_replay_loads_real_bars_without_demo_fallback():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/stocks/bars"
        assert request.url.params["timeframe"] == "1Min"
        assert request.url.params["feed"] == "iex"
        assert request.headers["APCA-API-KEY-ID"] == "test-key"
        return httpx.Response(
            200,
            json={
                "bars": {
                    "AAPL": [
                        {
                            "t": "2026-01-02T14:30:00Z",
                            "o": 250.0,
                            "h": 251.0,
                            "l": 249.5,
                            "c": 250.5,
                            "v": 120000,
                        }
                    ],
                    "SPY": [
                        {
                            "t": "2026-01-02T14:30:00Z",
                            "o": 610.0,
                            "h": 611.0,
                            "l": 609.5,
                            "c": 610.5,
                            "v": 150000,
                        }
                    ],
                },
                "next_page_token": None,
            },
        )

    settings = Settings(
        nancy_replay_historical_source="alpaca",
        nancy_replay_alpaca_feed="iex",
        alpaca_paper_api_key=SecretStr("test-key"),
        alpaca_paper_secret_key=SecretStr("test-secret"),
    )
    provider = HistoricalReplayProvider(
        settings,
        date(2026, 1, 2),
        transport=httpx.MockTransport(handler),
    )

    await provider.initialize()
    bars = await provider.get_bars("AAPL", limit=10)
    quote = await provider.get_quote("AAPL")

    assert provider.historical_data_source == "alpaca_iex_real_1min_bars_real_execution_nbbo"
    assert len(bars) == 1
    assert bars[0].close == 250.5
    assert bars[0].volume == 120000
    assert quote.last == 250.5
    assert quote.bid < quote.last < quote.ask
    assert any("Scanner bid/ask" in item for item in provider.limitations)


@pytest.mark.asyncio
async def test_alpaca_replay_execution_quote_uses_latest_nbbo_not_future_quote():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/stocks/bars":
            return httpx.Response(
                200,
                json={
                    "bars": {
                        "AAPL": [
                            {
                                "t": "2026-01-02T14:30:00Z",
                                "o": 250.0,
                                "h": 251.0,
                                "l": 249.5,
                                "c": 250.5,
                                "v": 120000,
                            }
                        ]
                    },
                    "next_page_token": None,
                },
            )
        assert request.url.path == "/v2/stocks/quotes"
        assert request.url.params["feed"] == "sip"
        return httpx.Response(
            200,
            json={
                "quotes": {
                    "AAPL": [
                        {"t": "2026-01-02T14:31:30Z", "bp": 251.0, "ap": 251.2},
                        {"t": "2026-01-02T14:30:55Z", "bp": 250.45, "ap": 250.55},
                        {"t": "2026-01-02T14:30:40Z", "bp": 250.40, "ap": 250.60},
                    ]
                }
            },
        )

    settings = Settings(
        nancy_replay_historical_source="alpaca",
        nancy_replay_alpaca_feed="sip",
        alpaca_paper_api_key=SecretStr("test-key"),
        alpaca_paper_secret_key=SecretStr("test-secret"),
    )
    provider = HistoricalReplayProvider(
        settings,
        date(2026, 1, 2),
        transport=httpx.MockTransport(handler),
    )
    provider.set_time(datetime(2026, 1, 2, 14, 31, tzinfo=UTC))

    quote = await provider.get_execution_quote("AAPL")

    assert quote.bid == 250.45
    assert quote.ask == 250.55
    assert quote.timestamp == datetime(2026, 1, 2, 14, 30, 55, tzinfo=UTC)


@pytest.mark.asyncio
async def test_alpaca_replay_fails_closed_without_credentials():
    settings = Settings(nancy_replay_historical_source="alpaca")
    provider = HistoricalReplayProvider(settings, date(2026, 1, 2))

    with pytest.raises(RuntimeError, match="demo fallback is disabled"):
        await provider.initialize()

    assert provider.historical_data_source.startswith("alpaca_")
    assert provider._bars_by_symbol == {}


@pytest.mark.asyncio
async def test_alpaca_replay_fails_closed_on_http_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "subscription does not permit requested feed"})

    settings = Settings(
        nancy_replay_historical_source="alpaca",
        nancy_replay_alpaca_feed="sip",
        alpaca_paper_api_key=SecretStr("test-key"),
        alpaca_paper_secret_key=SecretStr("test-secret"),
    )
    provider = HistoricalReplayProvider(
        settings,
        date(2026, 1, 2),
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(RuntimeError, match="HTTP 403"):
        await provider.initialize()

    assert provider._bars_by_symbol == {symbol: [] for symbol in await provider.list_tradable_symbols()}
