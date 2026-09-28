import asyncio
from datetime import UTC, date, datetime, timedelta
from math import sin

import httpx
import pandas as pd

from app.adapters.market_data.alpaca import DEFAULT_SYMBOLS
from app.adapters.market_data.base import MarketDataProvider
from app.config import Settings
from app.domain.enums import MarketDataMode
from app.domain.schemas import Bar, DataCapability, MarketSessionStatus, Quote
from app.services.market_clock import EASTERN, MarketClock


class HistoricalReplayProvider(MarketDataProvider):
    """Chronological historical provider for Replay Practice.

    Demo mode uses deterministic generated bars. Alpaca mode loads real 1-minute historical
    stock bars and fails closed if credentials/data are unavailable. Public methods expose only
    data at or before `simulated_clock`, preventing look-ahead leakage.
    """

    def __init__(
        self,
        settings: Settings,
        replay_date: date,
        starting_clock: datetime | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.replay_date = replay_date
        self.market_clock = MarketClock(settings)
        self._bars_by_symbol: dict[str, list[Bar]] = {}
        self._transport = transport
        self._alpaca_initialized = False
        self._alpaca_load_lock = asyncio.Lock()
        self.options_data_available = False

        if settings.nancy_replay_historical_source == "alpaca":
            feed = settings.nancy_replay_alpaca_feed
            self.historical_data_source = f"alpaca_{feed}_real_1min_bars_modeled_quotes"
            self.limitations = [
                f"Real Alpaca {feed.upper()} 1-minute historical stock bars are used for price and volume.",
                "Historical bid/ask quote tape is not loaded; bid/ask is conservatively modeled from the latest visible real bar.",
                "Historical options contract data is unavailable; calls, puts, and spreads are marked unavailable instead of estimated from stock prices.",
                "Historical news, SEC filing, and macro catalyst feeds are not connected yet, so verified Catalyst Score remains unavailable.",
            ]
        else:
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

    @property
    def using_real_historical_bars(self) -> bool:
        return self.settings.nancy_replay_historical_source == "alpaca"

    async def initialize(self) -> None:
        if self.using_real_historical_bars:
            await self._load_alpaca_bars()

    async def capability(self) -> DataCapability:
        if self.using_real_historical_bars:
            feed = self.settings.nancy_replay_alpaca_feed
            return DataCapability(
                mode=MarketDataMode.BASIC,
                full_consolidated_equities=feed == "sip",
                real_time_options=False,
                full_market_scanner=False,
                status_label="Real Historical Bars",
                message=(
                    f"Replay is using real Alpaca {feed.upper()} 1-minute historical stock bars. "
                    "Historical bid/ask remains modeled and historical catalysts/options are unavailable."
                ),
            )
        return DataCapability(
            mode=MarketDataMode.BASIC,
            full_consolidated_equities=False,
            real_time_options=False,
            full_market_scanner=False,
            status_label="Replay Basic",
            message="Replay Practice is using Basic historical demo bars. Options/news/SEC/macro replay data are unavailable.",
        )

    async def entitlement_test(self) -> DataCapability:
        if self.using_real_historical_bars:
            await self.initialize()
        return await self.capability()

    async def list_tradable_symbols(self) -> list[str]:
        return DEFAULT_SYMBOLS

    async def get_quote(self, symbol: str) -> Quote:
        await self.initialize()
        visible = self._visible_bars(symbol)
        if not visible:
            return Quote(
                symbol=symbol,
                bid=0,
                ask=0,
                last=0,
                volume=0,
                avg_volume=1 if self.using_real_historical_bars else 500_000,
                timestamp=self.current_time(),
            )
        bar = visible[-1]
        if self.using_real_historical_bars:
            spread_bps = max(0.0, self.settings.nancy_replay_modeled_spread_bps)
            spread = max(0.01, bar.close * spread_bps / 10_000)
            elapsed_volume = sum(item.volume for item in visible)
            recent = visible[-min(20, len(visible)) :]
            recent_avg_minute_volume = sum(item.volume for item in recent) / max(1, len(recent))
            expected_elapsed_volume = max(1, int(recent_avg_minute_volume * len(visible)))
            return Quote(
                symbol=symbol,
                bid=round(max(0.01, bar.close - spread / 2), 2),
                ask=round(bar.close + spread / 2, 2),
                last=bar.close,
                volume=max(1, elapsed_volume),
                avg_volume=expected_elapsed_volume,
                timestamp=bar.timestamp,
            )

        spread = max(0.02, bar.close * 0.002)
        elapsed_volume = sum(item.volume for item in visible)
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
        await self.initialize()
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
        """Advance chronologically and expose one final close-management tick."""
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
        if self.using_real_historical_bars:
            raise RuntimeError(
                f"Real historical bars for {symbol} were requested before Alpaca initialization; demo fallback is disabled."
            )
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

    async def _get_historical_page(self, client, params, headers, *, retry_empty: bool = False):
        """Retry bounded transient historical-data gaps without substituting demo data."""
        for attempt in range(5):
            response = await client.get("/v2/stocks/bars", params=params, headers=headers)
            if response.status_code == 429:
                if attempt == 4:
                    return response
                try:
                    delay = float(response.headers.get("Retry-After", "60"))
                except ValueError:
                    delay = 60.0
                await asyncio.sleep(max(60.0, min(delay, 300.0)))
                continue

            if retry_empty and response.is_success and attempt < 2:
                try:
                    payload = response.json()
                except ValueError:
                    return response
                raw_bars = payload.get("bars")
                has_any_bars = isinstance(raw_bars, dict) and any(
                    isinstance(items, list) and items for items in raw_bars.values()
                )
                if isinstance(raw_bars, dict) and not has_any_bars:
                    await asyncio.sleep(float(attempt + 1))
                    continue

            return response
        raise AssertionError("unreachable")

    async def _load_alpaca_bars(self) -> None:
        if self._alpaca_initialized:
            return
        async with self._alpaca_load_lock:
            if self._alpaca_initialized:
                return
            if not self.settings.alpaca_paper_api_key or not self.settings.alpaca_paper_secret_key:
                raise RuntimeError(
                    "Real historical replay requires ALPACA_PAPER_API_KEY and ALPACA_PAPER_SECRET_KEY; demo fallback is disabled."
                )
            self._bars_by_symbol = {symbol: [] for symbol in DEFAULT_SYMBOLS}
            bounds = self.session_bounds()
            if not bounds:
                self._alpaca_initialized = True
                return
            open_utc, close_utc = bounds
            headers = {
                "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value(),
                "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value(),
            }
            params: dict[str, str | int] = {
                "symbols": ",".join(DEFAULT_SYMBOLS),
                "timeframe": "1Min",
                "start": open_utc.isoformat(),
                "end": close_utc.isoformat(),
                "limit": 10_000,
                "feed": self.settings.nancy_replay_alpaca_feed,
                "adjustment": "all",
                "sort": "asc",
            }
            total = 0
            page_token: str | None = None
            async with httpx.AsyncClient(
                base_url=self.settings.alpaca_market_data_base_url,
                timeout=30,
                transport=self._transport,
            ) as client:
                while True:
                    request_params = dict(params)
                    if page_token:
                        request_params["page_token"] = page_token
                    response = await self._get_historical_page(
                        client,
                        request_params,
                        headers,
                        retry_empty=page_token is None,
                    )
                    try:
                        response.raise_for_status()
                    except httpx.HTTPStatusError as exc:
                        status = exc.response.status_code
                        raise RuntimeError(
                            f"Alpaca real historical replay request failed with HTTP {status}; demo fallback is disabled."
                        ) from exc
                    payload = response.json()
                    raw_bars = payload.get("bars") or {}
                    if not isinstance(raw_bars, dict):
                        raise TypeError("Alpaca historical response had an unexpected bars format.")
                    for symbol, items in raw_bars.items():
                        if symbol not in self._bars_by_symbol or not isinstance(items, list):
                            continue
                        for item in items:
                            try:
                                timestamp = datetime.fromisoformat(str(item["t"]))
                                bar = Bar(
                                    symbol=symbol,
                                    timestamp=self._as_utc(timestamp),
                                    open=float(item["o"]),
                                    high=float(item["h"]),
                                    low=float(item["l"]),
                                    close=float(item["c"]),
                                    volume=int(item["v"]),
                                )
                            except (KeyError, TypeError, ValueError) as exc:
                                raise RuntimeError("Alpaca historical response contained an invalid bar.") from exc
                            if open_utc <= bar.timestamp < close_utc:
                                self._bars_by_symbol[symbol].append(bar)
                                total += 1
                    page_token = payload.get("next_page_token")
                    if not page_token:
                        break
            for symbol in DEFAULT_SYMBOLS:
                self._bars_by_symbol[symbol].sort(key=lambda bar: bar.timestamp)
            if total == 0:
                feed = self.settings.nancy_replay_alpaca_feed.upper()
                raise RuntimeError(
                    f"Alpaca returned no {feed} historical bars for {self.replay_date}; demo fallback is disabled."
                )
            missing = [symbol for symbol, bars in self._bars_by_symbol.items() if not bars]
            if missing:
                self.limitations.append(
                    "Alpaca returned no bars for these symbols on this session: " + ", ".join(sorted(missing))
                )
            self._alpaca_initialized = True

    def _as_utc(self, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

