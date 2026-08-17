from datetime import UTC, date, datetime

from app.config import Settings
from app.domain.enums import MarketSession
from app.services.market_clock import MarketClock


def test_clock_uses_america_new_york_date_not_utc_date():
    clock = MarketClock(Settings())

    status = clock.status(datetime(2026, 8, 16, 2, 35, tzinfo=UTC))

    assert status.as_of_america_new_york.date() == date(2026, 8, 15)
    assert status.session == MarketSession.CLOSED
    assert status.orders_allowed is False
    assert status.timezone == "America/New_York"


def test_weekend_is_closed():
    clock = MarketClock(Settings())

    status = clock.status(datetime(2026, 8, 15, 14, 0, tzinfo=UTC))

    assert status.session == MarketSession.CLOSED
    assert status.orders_allowed is False


def test_us_market_holiday_is_holiday_closed():
    clock = MarketClock(Settings())

    status = clock.status(datetime(2026, 7, 3, 14, 0, tzinfo=UTC))

    assert status.session == MarketSession.HOLIDAY
    assert status.is_holiday is True
    assert status.orders_allowed is False


def test_daylight_saving_spring_session_opens_at_930_new_york():
    clock = MarketClock(Settings())

    status = clock.status(datetime(2026, 3, 9, 13, 31, tzinfo=UTC))

    assert status.session == MarketSession.REGULAR
    assert status.orders_allowed is True
    assert status.regular_open is not None
    assert status.regular_open.hour == 9
    assert status.regular_open.minute == 30
    assert status.regular_open.utcoffset().total_seconds() == -4 * 3600


def test_daylight_saving_fall_session_opens_at_930_new_york():
    clock = MarketClock(Settings())

    status = clock.status(datetime(2026, 11, 2, 14, 31, tzinfo=UTC))

    assert status.session == MarketSession.REGULAR
    assert status.orders_allowed is True
    assert status.regular_open is not None
    assert status.regular_open.hour == 9
    assert status.regular_open.minute == 30
    assert status.regular_open.utcoffset().total_seconds() == -5 * 3600


def test_early_close_session_moves_to_after_hours_after_close():
    clock = MarketClock(Settings())

    regular = clock.status(datetime(2026, 11, 27, 17, 45, tzinfo=UTC))
    after = clock.status(datetime(2026, 11, 27, 18, 30, tzinfo=UTC))

    assert regular.session == MarketSession.REGULAR
    assert regular.early_close is True
    assert regular.orders_allowed is True
    assert after.session == MarketSession.AFTER_HOURS
    assert after.early_close is True
    assert after.orders_allowed is False
