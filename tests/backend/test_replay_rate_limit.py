from datetime import date
from unittest.mock import AsyncMock

import httpx
import pytest

from app.adapters.market_data.replay import HistoricalReplayProvider
from app.config import Settings


@pytest.mark.asyncio
@pytest.mark.parametrize("statuses, expected_calls", [([429, 200], 2), ([401], 1), ([429] * 5, 5)])
async def test_historical_rate_limit_retry_is_bounded(monkeypatch, statuses, expected_calls):
    sleep = AsyncMock()
    monkeypatch.setattr("app.adapters.market_data.replay.asyncio.sleep", sleep)
    responses = iter(statuses)
    def handler(request):
        status = next(responses)
        bars = {"SPY": [{"t": "2026-01-02T14:30:00+00:00"}]} if status == 200 else {}
        return httpx.Response(status, json={"bars": bars}, headers={"Retry-After": "1"})
    provider = HistoricalReplayProvider(Settings(), date(2026, 1, 2))
    async with httpx.AsyncClient(base_url="https://example.test", transport=httpx.MockTransport(handler)) as client:
        response = await provider._get_historical_page(client, {}, {})
    assert response.status_code == statuses[-1]
    assert sleep.await_count == expected_calls - 1
    for call in sleep.await_args_list:
        assert call.args[0] >= 60


@pytest.mark.asyncio
async def test_historical_empty_first_page_retries_then_succeeds(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("app.adapters.market_data.replay.asyncio.sleep", sleep)
    payloads = iter([
        {"bars": {}},
        {"bars": {}},
        {"bars": {"SPY": [{"t": "2026-01-02T14:30:00+00:00"}]}},
    ])

    def handler(request):
        return httpx.Response(200, json=next(payloads))

    provider = HistoricalReplayProvider(Settings(), date(2026, 1, 2))
    async with httpx.AsyncClient(base_url="https://example.test", transport=httpx.MockTransport(handler)) as client:
        response = await provider._get_historical_page(client, {}, {}, retry_empty=True)

    assert response.status_code == 200
    assert response.json()["bars"]["SPY"]
    assert sleep.await_count == 2
    assert [call.args[0] for call in sleep.await_args_list] == [1.0, 2.0]


@pytest.mark.asyncio
async def test_historical_empty_retry_stays_fail_closed(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("app.adapters.market_data.replay.asyncio.sleep", sleep)
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"bars": {}})

    provider = HistoricalReplayProvider(Settings(), date(2026, 1, 2))
    async with httpx.AsyncClient(base_url="https://example.test", transport=httpx.MockTransport(handler)) as client:
        response = await provider._get_historical_page(client, {}, {}, retry_empty=True)

    assert response.status_code == 200
    assert response.json()["bars"] == {}
    assert calls == 3
    assert sleep.await_count == 2
