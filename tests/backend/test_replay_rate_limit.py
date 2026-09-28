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
        return httpx.Response(next(responses), json={"bars": {}}, headers={"Retry-After": "1"})
    provider = HistoricalReplayProvider(Settings(), date(2026, 1, 2))
    async with httpx.AsyncClient(base_url="https://example.test", transport=httpx.MockTransport(handler)) as client:
        response = await provider._get_historical_page(client, {}, {})
    assert response.status_code == statuses[-1]
    assert sleep.await_count == expected_calls - 1
    for call in sleep.await_args_list:
        assert call.args[0] >= 60
