from datetime import date

from app.adapters.market_data.replay import HistoricalReplayProvider
from app.config import Settings


def test_replay_exposes_final_close_management_tick_before_completion():
    provider = HistoricalReplayProvider(Settings(), date(2026, 3, 9))
    bounds = provider.session_bounds()
    assert bounds is not None
    open_time, close_time = bounds

    provider.set_time(open_time)
    still_running = provider.advance(10_000)

    assert still_running is True
    assert provider.current_time() == close_time
    assert provider.is_complete() is True

    still_running = provider.advance(1)

    assert still_running is False
    assert provider.current_time() == close_time
