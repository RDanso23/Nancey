from datetime import UTC, date, datetime, timedelta
from math import sin

import pandas as pd

from app.adapters.market_data.alpaca import DEFAULT_SYMBOLS
from app.adapters.market_data.base import MarketDataProvider
from app.config import Settings
from app.domain.enums import MarketDataMode
from app.domain.schemas import Bar, DataCapability, MarketSessionStatus, Quote
from app.services.market_clock import EASTERN, MarketClock


class HistoricalReplayProvider(MarketDataProvider):
    """Chronological historical provider for Replay Practice.

    Basic mode uses deterministic demo bars and labels the limitation. The provider's public
    methods only expose data at or before `simulated_clock`, which prevents look-ahead leakage.
    """

    def __init__(
        self,
        settings: Settings,
        replay_date: date,
        starting_clock: datetime | None = None,
    ) -> None:
        self.settings = settings
        self.replay_date = replay_date
        self.market_clock = MarketClock(settings)
        self._bars_by_symbol: dict[str, list[Bar]] = {}
        self.options_data_available = False
        self.historical_data_source = "basic_demo_historical"
        self.limitations = [
            "Basic Replay uses deterministic historical demo bars when full historical data is unavailable.",
            "Historical options contract data is unavailable; calls, puts, and spreads are marked unavailable instead of estimated from stock prices.",
            "News, SEC filing, and macro replay feeds are not connected in Basic mode.",
        ]
        open_close = self.session_bounds()
        if starting_clock:
            self._simulated_clock = self._as_utc(starting_clock)
        elif open_close:
            self._simulated_clock = open_close[0]
        else:
            self._simulated_clock = datetime.combine(replay_date, datetime.min.time(), tzinfo=EASTERN).replace(
                hour=12
            ).astimezone(UTC)

    async def capability(self) -> DataCapability:
        return DataCapability(
            mode=MarketDataMode.BASIC,
            full_consolidated_equities=False,
            real_time_options=False,
            full_market_scanner=False,
            status_label="Replay Basic",
            message="Replay Practice is using Basic historical demo bars. Options/news/SEC/macro replay data are unavailable.",
        )

    async def entitlement_test(self) -> DataCapability:
        return await self.capability()

    async def list_tradable_symbols(self) -> list[str]:
        return DEFAULT_SYMBOLS

    async def get_quote(self, symbol: str) -> Quote:
        bars = await self.get_bars(symbol, limit=1)
        if not bars:
            return Quote(
                symbol=symbol,
                bid=0,
                ask=0,
                last=0,
                volume=0,
                avg_volume=500_000,
                timestamp=self.current_time(),
            )
        bar = bars[-1]
        spread = max(0.02, bar.close * 0.002)
        elapsed_volume = sum(item.volume for item in self._visible_bars(symbol))
        return Quote(
            symbol=symbol,
            bid=round(bar.close - spread / 2, 2),
            ask=round(bar.close + spread / 2, 2),
            last=bar.close,
            volume=max(elapsed_volume, bar.volume),
            avg_volume=500_000,
            timestamp=bar.timestamp,
        )

    async def get_bars(self, symbol: str, timeframe: str = "1Min", limit: int = 60) -> list[Bar]:
        del timeframe
        visible = self._visible_bars(symbol)
        return visible[-limit:]

    def current_time(self) -> datetime:
        return self._simulated_clock

    def set_time(self, value: datetime) -> None:
        self._simulated_clock = self._as_utc(value)

    def market_status(self) -> MarketSessionStatus:
        return self.market_clock.status(self.current_time())

    def status(self, now: datetime | None = None) -> MarketSessionStatus:
        del now
        return self.market_status()

    def session_bounds(self, replay_date: date | None = None) -> tuple[datetime, datetime] | None:
        target = replay_date or self.replay_date
        label = pd.Timestamp(target)
        if not self.market_clock.calendar.is_session(label):
            return None
        return (
            self.market_clock.calendar.session_open(label).to_pydatetime().astimezone(UTC),
            self.market_clock.calendar.session_close(label).to_pydatetime().astimezone(UTC),
        )

    def advance(self, minutes: int = 1) -> bool:
        """Advance chronologically and expose one final close-management tick.

        When a step reaches the session close, return True once with the simulated clock exactly
        at the close. ReplayPracticeTrader then gets a final tick to refresh quotes and manage/exit
        positions using the latest visible bar. A subsequent advance returns False and completes
        the replay day. This avoids stale cached EOD exits without weakening broker freshness rules.
        """
        bounds = self.session_bounds()
        if not bounds:
            return False
        _, close_utc = bounds
        if self._simulated_clock >= close_utc:
            return False
        next_time = self._simulated_clock + timedelta(minutes=minutes)
        if next_time >= close_utc:
            self._simulated_clock = close_utc
            return True
        self._simulated_clock = next_time
        return True

    def is_complete(self) -> bool:
        bounds = self.session_bounds()
        return not bounds or self.current_time() >= bounds[1]

    def next_trading_day(self) -> date:
        label = pd.Timestamp(self.replay_date) + pd.Timedelta(days=1)
        while not self.market_clock.calendar.is_session(label):
            label += pd.Timedelta(days=1)
        return label.date()

    def _visible_bars(self, symbol: str) -> list[Bar]:
        all_bars = self._bars(symbol)
        return [bar for bar in all_bars if bar.timestamp <= self.current_time()]

    def _bars(self, symbol: str) -> list[Bar]:
        if symbol not in self._bars_by_symbol:
            self._bars_by_symbol[symbol] = self._build_bars(symbol)
        return self._bars_by_symbol[symbol]

    def _build_bars(self, symbol: str) -> list[Bar]:
        bounds = self.session_bounds()
        if not bounds:
            return []
        open_utc, close_utc = bounds
        seed = sum(ord(char) for char in f"{symbol}{self.replay_date.isoformat()}")
        base = 45 + (seed % 240)
        drift = ((seed % 17) - 4) / 15_000
        volatility = 0.002 + (seed % 9) / 6000
        bars: list[Bar] = []
        current = open_utc
        price = float(base)
        idx = 0
        while current < close_utc:
            wave = sin(idx / 8 + seed % 5) * volatility
            open_price = price
            close = max(3.01, price * (1 + drift + wave))
            high = max(open_price, close) * (1 + volatility)
            low = min(open_price, close) * (1 - volatility)
            bars.append(
                Bar(
                    symbol=symbol,
                    timestamp=current,
                    open=round(open_price, 2),
                    high=round(high, 2),
                    low=round(low, 2),
                    close=round(close, 2),
                    volume=25_000 + (idx * 600) + (seed % 2500),
                )
            )
            price = close
            current += timedelta(minutes=1)
            idx += 1
        return bars

    def _as_utc(self, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
