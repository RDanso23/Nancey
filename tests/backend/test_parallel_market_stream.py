import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from app.adapters.market_data.streaming import AlpacaLiveEventHub
from app.config import Settings


def _bar(symbol: str, timestamp: datetime, close: float, volume: int) -> dict:
    return {
        "T": "b",
        "S": symbol,
        "o": close,
        "h": close * 1.001,
        "l": close * 0.999,
        "c": close,
        "v": volume,
        "t": timestamp.isoformat().replace("+00:00", "Z"),
    }


def _trade(symbol: str, timestamp: datetime, price: float, size: int = 100) -> dict:
    return {
        "T": "t",
        "S": symbol,
        "p": price,
        "s": size,
        "t": timestamp.isoformat().replace("+00:00", "Z"),
    }


def test_same_timestamp_spikes_are_batched_without_losing_other_symbol_state():
    settings = Settings(
        nancy_live_stream_enabled=False,
        nancy_spike_price_move_pct=0.01,
        nancy_spike_relative_volume=1.5,
        nancy_simultaneous_event_window_ms=250,
    )
    hub = AlpacaLiveEventHub(settings)
    start = datetime(2026, 8, 17, 14, 30, tzinfo=UTC)
    for minute in range(3):
        timestamp = start + timedelta(minutes=minute)
        hub.ingest_messages([
            _bar("AAPL", timestamp, 100 + minute * 0.1, 1000),
            _bar("NVDA", timestamp, 200 + minute * 0.1, 1000),
            _bar("MSFT", timestamp, 300 + minute * 0.1, 1000),
        ])
    spike_time = start + timedelta(minutes=3)
    hub.ingest_messages([
        _bar("AAPL", spike_time, 102.5, 3000),
        _bar("NVDA", spike_time, 204.0, 3500),
        _bar("MSFT", spike_time, 300.2, 900),
    ])
    batches = hub.drain_spike_batches()
    assert len(batches) == 1
    assert [event.symbol for event in batches[0].events] == ["AAPL", "NVDA"]
    assert hub.latest["MSFT"].last == 300.2
    assert hub.latest["AAPL"].timestamp == spike_time
    assert hub.latest["NVDA"].timestamp == spike_time


def test_subminute_trades_spiking_at_exact_same_time_share_one_batch():
    settings = Settings(
        nancy_live_stream_enabled=False,
        nancy_spike_trade_window_seconds=5,
        nancy_spike_price_move_pct=0.01,
        nancy_spike_relative_volume=20,
        nancy_simultaneous_event_window_ms=250,
    )
    hub = AlpacaLiveEventHub(settings)
    start = datetime(2026, 8, 17, 14, 30, 0, tzinfo=UTC)
    hub.ingest_messages([
        _trade("AAPL", start, 100.0),
        _trade("NVDA", start, 200.0),
        _trade("MSFT", start, 300.0),
    ])
    spike_time = start + timedelta(seconds=1)
    hub.ingest_messages([
        _trade("AAPL", spike_time, 101.5),
        _trade("NVDA", spike_time, 203.0),
        _trade("MSFT", spike_time, 300.1),
    ])
    batches = hub.drain_spike_batches()
    assert len(batches) == 1
    assert [event.symbol for event in batches[0].events] == ["AAPL", "NVDA"]
    assert all(event.timestamp == spike_time for event in batches[0].events)
    assert all(event.trigger == "trade_price" for event in batches[0].events)
    assert hub.latest["MSFT"].last == 300.1


@pytest.mark.asyncio
async def test_spikes_from_separate_websocket_frames_coalesce_before_wakeup():
    settings = Settings(
        nancy_live_stream_enabled=True,
        alpaca_paper_api_key=SecretStr("test-key"),
        alpaca_paper_secret_key=SecretStr("test-secret"),
        nancy_spike_trade_window_seconds=5,
        nancy_spike_price_move_pct=0.01,
        nancy_spike_relative_volume=20,
        nancy_simultaneous_event_window_ms=250,
    )
    hub = AlpacaLiveEventHub(settings)
    start = datetime(2026, 8, 17, 14, 30, 0, tzinfo=UTC)
    hub.ingest_messages([
        _trade("AAPL", start, 100.0),
        _trade("NVDA", start, 200.0),
    ])
    waiter = asyncio.create_task(hub.wait_for_spikes(1.0))
    spike_time = start + timedelta(seconds=1)
    hub.ingest_messages([_trade("AAPL", spike_time, 101.5)])
    await asyncio.sleep(0.05)
    hub.ingest_messages([_trade("NVDA", spike_time, 203.0)])
    batches = await waiter
    assert len(batches) == 1
    assert [event.symbol for event in batches[0].events] == ["AAPL", "NVDA"]
    assert all(event.timestamp == spike_time for event in batches[0].events)
