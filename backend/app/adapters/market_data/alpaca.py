from datetime import UTC, datetime, timedelta
from math import sin

import httpx

from app.adapters.market_data.base import MarketDataProvider
from app.adapters.market_data.streaming import AlpacaLiveEventHub, SpikeBatch
from app.config import Settings
from app.domain.enums import MarketDataMode
from app.domain.schemas import Bar, DataCapability, Quote

DEFAULT_SYMBOLS = [
    "AAPL",
    "AMD",
    "AVGO",
    "META",
    "MSFT",
    "NVDA",
    "QQQ",
    "SMCI",
    "SPY",
    "TSLA",
]


class AlpacaBasicProvider(MarketDataProvider):
    def __init__(self, settings: Settings):
        self.settings = settings
        self.feed = settings.nancy_market_data_alpaca_feed
        self.data_source_label = f"alpaca_{self.feed}_real" if settings.is_paper_configured else "deterministic_demo"
        self._quote_cache: dict[str, tuple[datetime, Quote]] = {}
        self._bars_cache: dict[tuple[str, str, int], tuple[datetime, list[Bar]]] = {}
        self.stream_hub = AlpacaLiveEventHub(settings)

    def _headers(self) -> dict[str, str] | None:
        if not self.settings.alpaca_paper_api_key or not self.settings.alpaca_paper_secret_key:
            return None
        return {
            "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value(),
        }

    async def _ensure_stream(self) -> None:
        if self.stream_hub.enabled:
            await self.stream_hub.start(DEFAULT_SYMBOLS)

    async def capability(self) -> DataCapability:
        real = self._headers() is not None
        stream_note = " WebSocket perception enabled." if real and self.settings.nancy_live_stream_enabled else ""
        return DataCapability(
            mode=MarketDataMode.BASIC,
            full_consolidated_equities=real and self.feed == "sip",
            real_time_options=False,
            full_market_scanner=False,
            status_label="Real Alpaca" if real else "Demo",
            message=(
                f"Real Alpaca {self.feed.upper()} stock data active.{stream_note}"
                if real
                else "Deterministic demo market data active; not valid for profitability claims."
            ),
        )

    async def list_tradable_symbols(self) -> list[str]:
        await self._ensure_stream()
        return DEFAULT_SYMBOLS

    def _cache_fresh(self, fetched_at: datetime) -> bool:
        return (datetime.now(tz=UTC) - fetched_at).total_seconds() < self.settings.nancy_market_data_cache_seconds

    @staticmethod
    def _timestamp(value: object) -> datetime:
        timestamp = datetime.fromisoformat(str(value))
        return timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=UTC)

    def _with_stream_quote(self, quote: Quote) -> Quote:
        state = self.stream_hub.quote_state(quote.symbol)
        if not state or not state.timestamp:
            return quote
        age = (datetime.now(tz=UTC) - state.timestamp.astimezone(UTC)).total_seconds()
        if age > self.settings.nancy_paper_stale_quote_seconds:
            return quote
        bid = state.bid if state.bid > 0 else quote.bid
        ask = state.ask if state.ask > 0 else quote.ask
        last = state.last if state.last > 0 else quote.last
        if bid <= 0 or ask <= 0 or last <= 0:
            return quote
        return Quote(
            symbol=quote.symbol,
            bid=bid,
            ask=ask,
            last=last,
            volume=quote.volume,
            avg_volume=quote.avg_volume,
            timestamp=state.timestamp,
        )

    async def get_quote(self, symbol: str) -> Quote:
        await self._ensure_stream()
        cached = self._quote_cache.get(symbol)
        if cached and self._cache_fresh(cached[0]):
            return self._with_stream_quote(cached[1].model_copy(deep=True))
        headers = self._headers()
        if headers:
            try:
                async with httpx.AsyncClient(base_url=self.settings.alpaca_market_data_base_url, timeout=8) as client:
                    response = await client.get(
                        f"/v2/stocks/{symbol}/snapshot",
                        params={"feed": self.feed},
                        headers=headers,
                    )
                    response.raise_for_status()
                    payload = response.json()
                latest_quote = payload.get("latestQuote") or {}
                latest_trade = payload.get("latestTrade") or {}
                daily_bar = payload.get("dailyBar") or {}
                previous_bar = payload.get("prevDailyBar") or {}
                minute_bar = payload.get("minuteBar") or {}
                bid = float(latest_quote.get("bp") or 0)
                ask = float(latest_quote.get("ap") or 0)
                last = float(latest_trade.get("p") or minute_bar.get("c") or ((bid + ask) / 2 if bid and ask else 0))
                source_timestamp = latest_quote.get("t") or latest_trade.get("t") or minute_bar.get("t")
                volume = int(daily_bar.get("v") or minute_bar.get("v") or 0)
                prior_volume = int(previous_bar.get("v") or volume or 1)
                if bid > 0 and ask > 0 and last > 0 and source_timestamp:
                    quote = Quote(
                        symbol=symbol,
                        bid=bid,
                        ask=ask,
                        last=last,
                        volume=max(1, volume),
                        avg_volume=max(1, prior_volume),
                        timestamp=self._timestamp(source_timestamp),
                    )
                    self._quote_cache[symbol] = (datetime.now(tz=UTC), quote)
                    return self._with_stream_quote(quote.model_copy(deep=True))
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                raise RuntimeError(
                    f"Alpaca real snapshot request failed for {symbol}; demo fallback is disabled when credentials are configured."
                ) from exc
            raise RuntimeError(
                f"Alpaca real snapshot for {symbol} did not contain a usable quote/trade timestamp; demo fallback is disabled."
            )
        return self._demo_quote(symbol)

    async def get_bars(self, symbol: str, timeframe: str = "1Min", limit: int = 60) -> list[Bar]:
        await self._ensure_stream()
        cache_key = (symbol, timeframe, limit)
        cached = self._bars_cache.get(cache_key)
        if cached and self._cache_fresh(cached[0]):
            return self._merge_stream_bars(symbol, timeframe, list(cached[1]), limit)
        headers = self._headers()
        if headers:
            try:
                async with httpx.AsyncClient(
                    base_url=self.settings.alpaca_market_data_base_url, timeout=8
                ) as client:
                    response = await client.get(
                        f"/v2/stocks/{symbol}/bars",
                        params={"timeframe": timeframe, "limit": limit, "feed": self.feed},
                        headers=headers,
                    )
                    response.raise_for_status()
                    payload = response.json().get("bars", [])
                    if payload:
                        bars = [
                            Bar(
                                symbol=symbol,
                                timestamp=self._timestamp(item["t"]),
                                open=float(item["o"]),
                                high=float(item["h"]),
                                low=float(item["l"]),
                                close=float(item["c"]),
                                volume=int(item["v"]),
                            )
                            for item in payload
                        ]
                        self._bars_cache[cache_key] = (datetime.now(tz=UTC), bars)
                        return self._merge_stream_bars(symbol, timeframe, list(bars), limit)
            except httpx.HTTPError as exc:
                raise RuntimeError(
                    f"Alpaca real bars request failed for {symbol}; demo fallback is disabled when credentials are configured."
                ) from exc
            raise RuntimeError(
                f"Alpaca real bars response for {symbol} was empty; demo fallback is disabled."
            )
        return self._demo_bars(symbol, limit)

    def _merge_stream_bars(
        self, symbol: str, timeframe: str, bars: list[Bar], limit: int
    ) -> list[Bar]:
        normalized = timeframe.lower().replace(" ", "")
        if normalized not in {"1min", "1m", "1t"}:
            return bars[-limit:]
        stream_bars = self.stream_hub.latest_stream_bars(symbol)
        if not stream_bars:
            return bars[-limit:]
        by_timestamp = {bar.timestamp: bar for bar in bars}
        for bar in stream_bars:
            by_timestamp[bar.timestamp] = bar
        return sorted(by_timestamp.values(), key=lambda item: item.timestamp)[-limit:]

    def drain_spike_batches(self) -> list[SpikeBatch]:
        return self.stream_hub.drain_spike_batches()

    async def entitlement_test(self) -> DataCapability:
        return await self.capability()

    def _demo_quote(self, symbol: str) -> Quote:
        base = 100 + (sum(ord(c) for c in symbol) % 250)
        intensity = (sum(ord(c) for c in symbol) % 9) / 10
        last = round(base * (1 + intensity / 20), 2)
        spread = max(0.02, last * 0.0025)
        return Quote(
            symbol=symbol,
            bid=round(last - spread / 2, 2),
            ask=round(last + spread / 2, 2),
            last=last,
            volume=400_000 + int(intensity * 1_200_000),
            avg_volume=500_000,
        )

    def _demo_bars(self, symbol: str, limit: int) -> list[Bar]:
        base = self._demo_quote(symbol).last
        now = datetime.now(tz=UTC)
        drift = ((sum(ord(c) for c in symbol) % 11) - 3) / 1000
        bars: list[Bar] = []
        price = base * (1 - drift * limit)
        for idx in range(limit):
            wave = sin(idx / 4) * 0.003
            close = price * (1 + drift + wave)
            high = max(price, close) * 1.003
            low = min(price, close) * 0.997
            bars.append(
                Bar(
                    symbol=symbol,
                    timestamp=now - timedelta(minutes=limit - idx),
                    open=round(price, 2),
                    high=round(high, 2),
                    low=round(low, 2),
                    close=round(close, 2),
                    volume=25_000 + idx * 750 + (sum(ord(c) for c in symbol) % 1000),
                )
            )
            price = close
        return bars


class AlpacaFullMarketProvider(AlpacaBasicProvider):
    async def capability(self) -> DataCapability:
        return DataCapability(
            mode=MarketDataMode.FULL_MARKET,
            full_consolidated_equities=True,
            real_time_options=True,
            full_market_scanner=True,
            status_label="Configured",
            message="Full-market mode selected. Entitlements must pass before live use.",
        )

    async def list_tradable_symbols(self) -> list[str]:
        await self._ensure_stream()
        headers = self._headers()
        if headers:
            try:
                async with httpx.AsyncClient(base_url=self.settings.alpaca_paper_base_url, timeout=15) as client:
                    response = await client.get(
                        "/v2/assets",
                        params={"status": "active", "asset_class": "us_equity"},
                        headers=headers,
                    )
                    response.raise_for_status()
                    symbols = [
                        item["symbol"]
                        for item in response.json()
                        if item.get("tradable") and item.get("easy_to_borrow", True)
                    ]
                    if symbols:
                        return symbols
            except httpx.HTTPError as exc:
                raise RuntimeError(
                    "Alpaca tradable-symbol request failed; default-symbol fallback is disabled when credentials are configured."
                ) from exc
            raise RuntimeError(
                "Alpaca returned no tradable symbols; default-symbol fallback is disabled when credentials are configured."
            )
        return DEFAULT_SYMBOLS

    async def entitlement_test(self) -> DataCapability:
        headers = self._headers()
        if not headers:
            return DataCapability(
                mode=MarketDataMode.FULL_MARKET,
                status_label="Inactive",
                message="Alpaca credentials are required before entitlement testing.",
            )
        try:
            async with httpx.AsyncClient(base_url=self.settings.alpaca_market_data_base_url, timeout=10) as client:
                equities = await client.get("/v2/stocks/SPY/quotes/latest", params={"feed": "sip"}, headers=headers)
                options = await client.get("/v1beta1/options/snapshots/SPY", params={"feed": "opra"}, headers=headers)
            return DataCapability(
                mode=MarketDataMode.FULL_MARKET,
                full_consolidated_equities=equities.status_code < 400,
                real_time_options=options.status_code < 400,
                full_market_scanner=equities.status_code < 400,
                status_label="Active" if equities.status_code < 400 else "Inactive",
                message="Full-market entitlement test completed.",
            )
        except httpx.HTTPError as exc:
            return DataCapability(
                mode=MarketDataMode.FULL_MARKET,
                status_label="Inactive",
                message=f"Full-market entitlement test failed: {exc.__class__.__name__}",
            )


class FutureDataProvider(AlpacaBasicProvider):
    pass
