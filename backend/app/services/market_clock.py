from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd

from app.config import Settings
from app.domain.enums import MarketSession
from app.domain.schemas import MarketSessionStatus, utc_now

EASTERN = ZoneInfo("America/New_York")
PREMARKET_START = time(4, 0)
AFTER_HOURS_END = time(20, 0)


class MarketClock:
    """XNYS market clock with America/New_York as Nancy's canonical trading timezone."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.calendar = xcals.get_calendar("XNYS")

    def status(self, now: datetime | None = None) -> MarketSessionStatus:
        current_utc = self._as_utc(now or utc_now())
        current_ny = current_utc.astimezone(EASTERN)
        session_label = pd.Timestamp(current_ny.date())
        extended = self.settings.nancy_allow_extended_hours_paper

        if not self.calendar.is_session(session_label):
            is_weekday = current_ny.weekday() < 5
            return MarketSessionStatus(
                session=MarketSession.HOLIDAY if is_weekday else MarketSession.CLOSED,
                label="MARKET CLOSED",
                is_open=False,
                orders_allowed=False,
                extended_hours_supported=extended,
                is_holiday=is_weekday,
                timezone="America/New_York",
                as_of_america_new_york=current_ny,
                timestamp=current_utc,
            )

        open_utc = self.calendar.session_open(session_label).to_pydatetime()
        close_utc = self.calendar.session_close(session_label).to_pydatetime()
        open_ny = open_utc.astimezone(EASTERN)
        close_ny = close_utc.astimezone(EASTERN)
        early_close = close_ny.time() < time(16, 0)

        if open_utc <= current_utc < close_utc:
            return MarketSessionStatus(
                session=MarketSession.REGULAR,
                label="REGULAR MARKET",
                is_open=True,
                orders_allowed=True,
                extended_hours_supported=extended,
                early_close=early_close,
                timezone="America/New_York",
                as_of_america_new_york=current_ny,
                regular_open=open_ny,
                regular_close=close_ny,
                timestamp=current_utc,
            )

        clock_time = current_ny.time()
        if PREMARKET_START <= clock_time < open_ny.time():
            return MarketSessionStatus(
                session=MarketSession.PREMARKET,
                label="PREMARKET",
                is_open=True,
                orders_allowed=extended,
                extended_hours_supported=extended,
                early_close=early_close,
                timezone="America/New_York",
                as_of_america_new_york=current_ny,
                regular_open=open_ny,
                regular_close=close_ny,
                timestamp=current_utc,
            )

        if close_ny.time() <= clock_time < AFTER_HOURS_END:
            return MarketSessionStatus(
                session=MarketSession.AFTER_HOURS,
                label="AFTER-HOURS",
                is_open=True,
                orders_allowed=extended,
                extended_hours_supported=extended,
                early_close=early_close,
                timezone="America/New_York",
                as_of_america_new_york=current_ny,
                regular_open=open_ny,
                regular_close=close_ny,
                timestamp=current_utc,
            )

        return MarketSessionStatus(
            session=MarketSession.CLOSED,
            label="MARKET CLOSED",
            is_open=False,
            orders_allowed=False,
            extended_hours_supported=extended,
            early_close=early_close,
            timezone="America/New_York",
            as_of_america_new_york=current_ny,
            regular_open=open_ny,
            regular_close=close_ny,
            timestamp=current_utc,
        )

    def _as_utc(self, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
