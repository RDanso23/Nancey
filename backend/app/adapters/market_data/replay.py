import asyncio
from datetime import UTC, date, datetime, timedelta
from math import sin

import httpx
import pandas as pd

from app.adapters.market_data.alpaca import DEFAULT_SYMBOLS
from app.adapters.market_data.base import MarketDataProvider
from app.adapters.market_data.http_resilience import alpaca_request_gate
from app.config import Settings
from app.domain.bar_utils import resample_bars
from app.domain.enums import MarketDataMode
from app.domain.schemas import Bar, DataCapability, MarketSessionStatus, Quote
from app.services.market_clock import EASTERN, MarketClock


class HistoricalReplayProvider(MarketDataProvider):
    """Chronological historical provider for Replay Practice.

    Demo mode uses deterministic generated bars. Alpaca mode loads real 1-minute historical
    stock bars and fails closed if credentials/data are unavailable. Public methods expose only
    data at or before `simulated_clock`, preventing look-ahead leakage. Scanner quotes can remain
    bar-derived for throughput, while execution quotes use the last real historical NBBO at or
    before the simulated clock.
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
        self._execution_quote_cache: dict[tuple[str, datetime], Quote] = {}
        self.options_data_available = False

        if settings.nancy_replay_historical_source == "alpaca":
            feed = settings.nancy_replay_alpaca_feed
            self.historical_data_source = f"alpaca_{feed}_real_1min_bars_real_execution_nbbo"
            self.limitations = [
                f"Real Alpaca {feed.upper()} 1-minute historical stock bars are used for price and volume.",
                "Scanner bid/ask is modeled from the latest visible real bar for throughput; actual replay entry/exit execution requires a real historical quote at or before the simulated clock.",
                "Historical options bars may be used for research, but option execution remains unavailable without point-in-time historical option BBO.",
                "Historical Alpaca news can be used only when its article timestamp is at or before the simulated clock; SEC/macro evidence is separately fail-closed.",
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
                status_label="Real Historical Bars + Execution NBBO",
                message=(
                    f"Replay uses real Alpaca {feed.upper()} 1-minute bars and requires real "
                    "historical stock quotes for simulated executions."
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
        """Fast scanner quote. Real replay executions must call get_execution_quote()."""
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

    async def get_execution_quote(self, symbol: str) -> Quote:
        """Return the last real stock quote at or before the simulated clock.

        This method is intentionally on-demand instead of preloading the full quote tape. It is
        used only when an entry, exit, partial exit, or pyramid needs an execution price.
        """
        if not self.using_real_historical_bars:
            return await self.get_quote(symbol)
        await self.initialize()
        current = self.current_time()
        cache_key = (symbol, current)
        cached = self._execution_quote_cache.get(cache_key)
        if cached:
            return cached.model_copy(deep=True)
        headers = self._alpaca_headers()
        if not headers:
            raise RuntimeError("Historical execution quote requires Alpaca credentials")
        start = current - timedelta(seconds=self.settings.nancy_replay_execution_quote_lookback_seconds)
        params: dict[str, str | int] = {
            "start": start.isoformat(),
            "end": current.isoformat(),
            "feed": self.settings.nancy_replay_alpaca_feed,
            "limit": 1000,
            "sort": "desc",
        }
        try:
            async with httpx.AsyncClient(
                base_url=self.settings.alpaca_market_data_base_url,
                timeout=15,
                transport=self._transport,
            ) as client:
                response = await alpaca_request_gate.get(
                    client,
                    f"/v2/stocks/{symbol}/quotes",
                    params=params,
                    headers=headers,
                )
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPError as exc:
            if self.settings.nancy_replay_require_real_execution_quotes:
                raise RuntimeError(
                    f"Alpaca historical execution quote failed for {symbol}; modeled execution fallback is disabled"
                ) from exc
            return await self.get_quote(symbol)

        quotes = payload.get("quotes") or []
        if not isinstance(quotes, list):
            raise TypeError(
                f"Alpaca single-symbol historical quote response for {symbol} had an unexpected format"
            )
        selected: tuple[datetime, float, float] | None = None
        for item in quotes:
            try:
                timestamp = self._as_utc(datetime.fromisoformat(str(item["t"])))
                bid = float(item["bp"])
                ask = float(item["ap"])
            except (KeyError, TypeError, ValueError):
                continue
            if timestamp > current or bid <= 0 or ask <= 0 or ask < bid:
                continue
            if selected is None or timestamp > selected[0]:
                selected = (timestamp, bid, ask)
        if selected is None:
            if self.settings.nancy_replay_require_real_execution_quotes:
                raise RuntimeError(
                    f"No real historical {self.settings.nancy_replay_alpaca_feed.upper()} quote was available for {symbol} at or before {current.isoformat()}"
                )
            return await self.get_quote(symbol)

        scanner_quote = await self.get_quote(symbol)
        timestamp, bid, ask = selected
        last = scanner_quote.last
        if last <= 0 or last < bid * 0.5 or last > ask * 1.5:
            last = (bid + ask) / 2
        quote = Quote(
            symbol=symbol,
            bid=bid,
            ask=ask,
            last=last,
            volume=scanner_quote.volume,
            avg_volume=scanner_quote.avg_volume,
            timestamp=timestamp,
        )
        self._execution_quote_cache[cache_key] = quote
        return quote.model_copy(deep=True)

    async def get_bars(self, symbol: str, timeframe: str = "1Min", limit: int = 60) -> list[Bar]:
        await self.initialize()
        visible = self._visible_bars(symbol)
        normalized = timeframe.lower().replace(" ", "")
        if normalized in {"1min", "1t", "1m"}:
            return visible[-limit:]
        minutes = {
            "5min": 5,
            "5t": 5,
            "15min": 15,
            "15t": 15,
            "1hour": 60,
            "1h": 60,
        }.get(normalized)
        if minutes is None:
            return []
        return resample_bars(visible, minutes)[-limit:]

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
            headers = self._alpaca_headers()
            assert headers is not None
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
                    response = await alpaca_request_gate.get(client, "/v2/stocks/bars", params=request_params, headers=headers)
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

    def _alpaca_headers(self) -> dict[str, str] | None:
        if not self.settings.alpaca_paper_api_key or not self.settings.alpaca_paper_secret_key:
            return None
        return {
            "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value(),
        }

    def _as_utc(self, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
