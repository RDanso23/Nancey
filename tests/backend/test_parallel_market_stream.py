from datetime import UTC, datetime, timedelta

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
        hub.ingest_messages(
            [
                _bar("AAPL", timestamp, 100 + minute * 0.1, 1000),
                _bar("NVDA", timestamp, 200 + minute * 0.1, 1000),
                _bar("MSFT", timestamp, 300 + minute * 0.1, 1000),
            ]
        )

    spike_time = start + timedelta(minutes=3)
    hub.ingest_messages(
        [
            _bar("AAPL", spike_time, 102.5, 3000),
            _bar("NVDA", spike_time, 204.0, 3500),
            _bar("MSFT", spike_time, 300.2, 900),
        ]
    )

    batches = hub.drain_spike_batches()

    assert len(batches) == 1
    assert [event.symbol for event in batches[0].events] == ["AAPL", "NVDA"]
    assert hub.latest["MSFT"].last == 300.2
    assert hub.latest["AAPL"].timestamp == spike_time
    assert hub.latest["NVDA"].timestamp == spike_time
