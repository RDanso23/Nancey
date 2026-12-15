from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.adapters.market_data.alpaca import (
    AlpacaBasicProvider,
    RealMarketDataUnavailable,
)
from app.config import Settings
from app.services.realtime_event_brain import RealtimeEventBrain


class FakePaperSession:
    async def tick(self):
        return {}


def settings(*, credentials=True, strict=True):
    return Settings(
        _env_file=None,
        nancy_require_real_market_data=strict,
        alpaca_paper_api_key="test-paper-key" if credentials else None,
        alpaca_paper_secret_key="test-paper-secret" if credentials else None,
    )


def quote_payload(timestamp=None):
    return {
        "quotes": {
            "AAPL": {
                "bp": 199.9,
                "ap": 200.1,
                "t": timestamp or datetime.now(UTC).isoformat(),
            }
        }
    }


def bar_payload():
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    return {
        "bars": [
            {
                "t": (now - timedelta(minutes=1)).isoformat(),
                "o": 200,
                "h": 202,
                "l": 199,
                "c": 201,
                "v": 41,
            },
            {
                "t": (now - timedelta(minutes=2)).isoformat(),
                "o": 199,
                "h": 201,
                "l": 198,
                "c": 200,
                "v": 37,
            },
        ]
    }


def provider_for(handler, *, strict=True):
    return AlpacaBasicProvider(
        settings(strict=strict), transport=httpx.MockTransport(handler)
    )


def assert_auth(request):
    assert request.headers["APCA-API-KEY-ID"] == "test-paper-key"
    assert request.headers["APCA-API-SECRET-KEY"] == "test-paper-secret"
    assert request.url.host == "data.alpaca.markets"
    assert request.url.params["feed"] == "iex"


def test_strict_real_mode_is_opt_in_and_live_orders_stay_disabled():
    default = Settings(_env_file=None)
    assert default.nancy_require_real_market_data is False
    assert default.nancy_live_trading_enabled is False
    assert settings().nancy_live_trading_enabled is False
    assert settings().nancy_trading_mode == "paper"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["quote", "bars"])
async def test_strict_missing_credentials_fail_without_creating_demo(operation):
    provider = AlpacaBasicProvider(settings(credentials=False))
    with pytest.raises(RealMarketDataUnavailable, match="credentials missing"):
        if operation == "quote":
            await provider.get_quote("AAPL")
        else:
            await provider.get_bars("AAPL")
    assert provider.realtime_quote_snapshot("AAPL") is None
    assert provider.realtime_bar_count("AAPL") == 0


@pytest.mark.asyncio
async def test_strict_status_never_claims_authenticated_stream_from_settings_alone():
    missing = await AlpacaBasicProvider(settings(credentials=False)).capability()
    configured = await AlpacaBasicProvider(settings()).capability()
    assert missing.status_label == "Unavailable"
    assert configured.status_label == "Configured"
    assert "do not verify" in configured.message


@pytest.mark.asyncio
async def test_authentic_quote_preserves_timestamp_and_unknown_volume_without_demo_evaluation():
    timestamp = datetime.now(UTC) - timedelta(seconds=2)
    requests = []

    def handler(request):
        requests.append(request)
        assert_auth(request)
        assert request.url.path == "/v2/stocks/quotes/latest"
        assert request.url.params["symbols"] == "AAPL"
        return httpx.Response(200, json=quote_payload(timestamp.isoformat()))

    provider = provider_for(handler)
    quote = await provider.get_quote("AAPL")
    assert quote.timestamp == timestamp
    assert quote.last == 200
    assert quote.volume == quote.avg_volume == 0
    assert quote.relative_volume == 0
    assert await provider.get_quote("AAPL") is quote
    assert len(requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 429, 500])
@pytest.mark.parametrize("operation", ["quote", "bars"])
async def test_http_errors_never_fall_back_to_synthetic_data(status, operation):
    def handler(request):
        assert_auth(request)
        return httpx.Response(
            status, json={"message": "provider detail must stay private"}
        )

    provider = provider_for(handler)
    with pytest.raises(RealMarketDataUnavailable) as error:
        if operation == "quote":
            await provider.get_quote("AAPL")
        else:
            await provider.get_bars("AAPL")
    assert "demo fallback disabled" in str(error.value)
    assert "provider detail" not in str(error.value)
    assert provider.realtime_quote_snapshot("AAPL") is None
    assert provider.realtime_bar_count("AAPL") == 0


@pytest.mark.asyncio
async def test_network_failure_is_a_safe_real_data_failure():
    def handler(request):
        raise httpx.ConnectError("do not expose private diagnostics", request=request)

    with pytest.raises(RealMarketDataUnavailable, match="ConnectError") as error:
        await provider_for(handler).get_quote("AAPL")
    assert "private diagnostics" not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload", [{}, {"quotes": {}}, {"quotes": {"AAPL": {"bp": 200}}}]
)
async def test_incomplete_quote_response_fails_closed(payload):
    provider = provider_for(lambda request: httpx.Response(200, json=payload))
    with pytest.raises(RealMarketDataUnavailable):
        await provider.get_quotes_bulk(["AAPL"])
    assert provider.realtime_quote_snapshot("AAPL") is None


@pytest.mark.asyncio
async def test_partial_bulk_quote_response_cannot_invent_missing_symbol():
    provider = provider_for(lambda request: httpx.Response(200, json=quote_payload()))
    with pytest.raises(RealMarketDataUnavailable, match="MSFT"):
        await provider.get_quotes_bulk(["AAPL", "MSFT"])
    assert provider.realtime_quote_snapshot("MSFT") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_time", [None, "", "not-a-time", "2026-01-02T10:00:00"])
async def test_missing_or_invalid_quote_source_time_is_never_minted_now(bad_time):
    payload = quote_payload()
    payload["quotes"]["AAPL"]["t"] = bad_time
    provider = provider_for(lambda request: httpx.Response(200, json=payload))
    with pytest.raises(RealMarketDataUnavailable, match="timestamp"):
        await provider.get_quote("AAPL")
    assert provider.realtime_quote_snapshot("AAPL") is None


@pytest.mark.asyncio
async def test_future_quote_source_time_is_rejected():
    payload = quote_payload((datetime.now(UTC) + timedelta(hours=1)).isoformat())
    provider = provider_for(lambda request: httpx.Response(200, json=payload))
    with pytest.raises(RealMarketDataUnavailable, match="future"):
        await provider.get_quote("AAPL")


@pytest.mark.asyncio
async def test_stale_actual_timestamp_is_preserved_for_existing_freshness_gate():
    timestamp = datetime.now(UTC) - timedelta(hours=4)
    provider = provider_for(
        lambda request: httpx.Response(200, json=quote_payload(timestamp.isoformat()))
    )
    quote = await provider.get_quote("AAPL")
    assert quote.timestamp == timestamp
    assert (datetime.now(UTC) - quote.timestamp).total_seconds() > 30


@pytest.mark.asyncio
async def test_authentic_bars_request_newest_data_and_return_chronological_actual_values():
    payload = bar_payload()

    def handler(request):
        assert_auth(request)
        assert request.url.path == "/v2/stocks/AAPL/bars"
        assert request.url.params["sort"] == "desc"
        start = datetime.fromisoformat(request.url.params["start"])
        assert timedelta(days=6) < datetime.now(UTC) - start < timedelta(days=8)
        assert request.url.params["timeframe"] == "1Min"
        assert request.url.params["limit"] == "2"
        return httpx.Response(200, json=payload)

    provider = provider_for(handler)
    bars = await provider.get_bars("AAPL", limit=2)
    assert [item.volume for item in bars] == [37, 41]
    assert [item.close for item in bars] == [200, 201]
    assert bars[-1].timestamp == datetime.fromisoformat(payload["bars"][0]["t"])
    assert provider.realtime_bar_count("AAPL") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [{}, {"bars": []}, {"bars": [{"o": 200}]}])
async def test_empty_or_incomplete_bars_response_never_creates_demo_bars(bad):
    provider = provider_for(lambda request: httpx.Response(200, json=bad))
    with pytest.raises(RealMarketDataUnavailable):
        await provider.get_bars("AAPL")
    assert provider.realtime_bar_count("AAPL") == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,value", [("t", None), ("h", 1), ("c", float("nan")), ("v", -1)]
)
async def test_invalid_bar_timestamp_ohlc_or_volume_never_enters_cache(field, value):
    payload = bar_payload()
    payload["bars"][0][field] = value
    # Mock json encoding forbids NaN. A JSON response body can contain the token;
    # Python's decoder accepts it, then strict numeric validation must reject it.
    import json

    provider = provider_for(
        lambda request: httpx.Response(200, content=json.dumps(payload).encode())
    )
    with pytest.raises(RealMarketDataUnavailable):
        await provider.get_bars("AAPL")
    assert provider.realtime_bar_count("AAPL") == 0


def test_strict_demo_helpers_are_forbidden_even_if_called_directly():
    provider = AlpacaBasicProvider(settings())
    with pytest.raises(RealMarketDataUnavailable, match="synthetic quotes"):
        provider._demo_quote("AAPL")
    with pytest.raises(RealMarketDataUnavailable, match="synthetic bars"):
        provider._demo_bars("AAPL", 2)


@pytest.mark.asyncio
async def test_missing_credentials_default_demo_mode_still_functions_explicitly():
    provider = AlpacaBasicProvider(settings(credentials=False, strict=False))
    assert (await provider.get_quote("AAPL")).last > 0
    assert len(await provider.get_bars("AAPL", limit=3)) == 3


@pytest.mark.asyncio
async def test_strict_websocket_quotes_and_observed_trades_do_not_fabricate_volume():
    provider = AlpacaBasicProvider(settings())
    brain = RealtimeEventBrain(provider.settings, provider, FakePaperSession())
    timestamp = datetime.now(UTC).isoformat()
    await brain._handle_message(
        {"T": "q", "S": "AAPL", "bp": 199.9, "ap": 200.1, "t": timestamp}
    )
    quote = provider.realtime_quote_snapshot("AAPL")
    assert quote.volume == quote.avg_volume == 0
    await brain._handle_message(
        {"T": "t", "S": "AAPL", "p": 200, "s": 7, "t": timestamp}
    )
    await brain._handle_message(
        {"T": "q", "S": "AAPL", "bp": 199.9, "ap": 200.1, "t": timestamp}
    )
    assert provider.realtime_quote_snapshot("AAPL").volume == 7
    assert provider.realtime_quote_snapshot("AAPL").avg_volume == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("timestamp", [None, "bad", "2026-01-02T10:00:00"])
async def test_strict_stream_missing_or_invalid_time_cannot_seed_cache(timestamp):
    provider = AlpacaBasicProvider(settings())
    brain = RealtimeEventBrain(provider.settings, provider, FakePaperSession())
    with pytest.raises(RealMarketDataUnavailable, match="timestamp"):
        await brain._handle_message(
            {"T": "q", "S": "AAPL", "bp": 199.9, "ap": 200.1, "t": timestamp}
        )
    assert brain.events_received == 0
    assert provider.realtime_quote_snapshot("AAPL") is None


@pytest.mark.asyncio
async def test_fresh_real_trade_cannot_retimestamp_stale_bid_ask_as_fresh():
    provider = AlpacaBasicProvider(settings())
    brain = RealtimeEventBrain(provider.settings, provider, FakePaperSession())
    old = datetime.now(UTC) - timedelta(seconds=45)
    await brain._handle_message(
        {"T": "q", "S": "AAPL", "bp": 199.9, "ap": 200.1, "t": old.isoformat()}
    )
    await brain._handle_message(
        {"T": "t", "S": "AAPL", "p": 201, "s": 7, "t": datetime.now(UTC).isoformat()}
    )
    cached = provider.realtime_quote_snapshot("AAPL")
    assert cached.timestamp == old
    assert cached.last == 201
    assert cached.volume == 7
    assert provider._fresh_realtime_quote("AAPL") is None


@pytest.mark.asyncio
async def test_failed_strict_stream_priming_cannot_seed_synthetic_bars():
    provider = provider_for(lambda request: httpx.Response(403))
    brain = RealtimeEventBrain(provider.settings, provider, FakePaperSession())
    brain._symbols = ["AAPL"]
    await brain._prime_bar_cache()
    assert provider.realtime_bar_count("AAPL") == 0
