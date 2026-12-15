from collections import deque
from datetime import UTC, datetime, timedelta
from math import isfinite, sin

import httpx

from app.adapters.market_data.base import MarketDataProvider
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


class RealMarketDataUnavailable(RuntimeError):
    """Real-feed collection failed; callers must not replace evidence with demo data."""


class AlpacaBasicProvider(MarketDataProvider):
    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self._transport = transport
        self._realtime_quotes: dict[str, Quote] = {}
        self._realtime_bars: dict[str, deque[Bar]] = {}

    @property
    def require_real_data(self) -> bool:
        return self.settings.nancy_require_real_market_data

    def _unavailable(self, reason: str) -> RealMarketDataUnavailable:
        return RealMarketDataUnavailable(f"Real market data required: {reason}; demo fallback disabled")

    def _headers(self) -> dict[str, str] | None:
        if not self.settings.alpaca_paper_api_key or not self.settings.alpaca_paper_secret_key:
            if self.require_real_data:
                raise self._unavailable("Alpaca paper market-data credentials missing")
            return None
        return {
            "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value(),
        }

    @property
    def realtime_stream_url(self) -> str:
        feed = self.settings.nancy_realtime_market_data_feed
        return f"wss://stream.data.alpaca.markets/v2/{feed}"

    async def capability(self) -> DataCapability:
        if self.require_real_data:
            return DataCapability(
                mode=MarketDataMode.BASIC,
                status_label="Configured" if self.settings.is_paper_configured else "Unavailable",
                message=(
                    "Strict real-feed mode; demo fallback disabled. Credentials alone do not "
                    "verify authentication, an active stream, or fresh observations."
                ),
            )
        realtime = self.settings.nancy_realtime_event_brain_enabled and self.settings.is_paper_configured
        return DataCapability(
            mode=MarketDataMode.BASIC,
            full_consolidated_equities=False,
            real_time_options=False,
            full_market_scanner=False,
            status_label="Active",
            message=(
                "Basic IEX data with real-time WebSocket event cache active."
                if realtime
                else "Basic data mode active. Whole-market and real-time options visibility are limited."
            ),
        )

    async def list_tradable_symbols(self) -> list[str]:
        return DEFAULT_SYMBOLS

    def update_realtime_quote(self, quote: Quote) -> None:
        if self.require_real_data:
            self._validate_quote(quote)
        self._realtime_quotes[quote.symbol] = quote

    def realtime_quote_snapshot(self, symbol: str) -> Quote | None:
        return self._realtime_quotes.get(symbol)

    def update_realtime_trade(self, symbol: str, price: float, size: int, timestamp: datetime) -> None:
        if self.require_real_data:
            self._validate_timestamp(timestamp)
            if not isfinite(price) or price <= 0 or size < 0:
                raise self._unavailable("invalid trade price or size")
        quote = self._realtime_quotes.get(symbol)
        if quote is None or price <= 0:
            return
        quote.last = price
        quote.volume = max(quote.volume + max(size, 0), quote.volume)
        # A new trade does not refresh the bid/ask source time. Re-stamping an
        # old quote would let paper fills bypass the existing stale-quote gate.
        if not self.require_real_data:
            quote.timestamp = timestamp

    def seed_realtime_bars(self, symbol: str, bars: list[Bar]) -> None:
        if self.require_real_data:
            for bar in bars:
                self._validate_bar(bar)
        bucket = deque(maxlen=240)
        bucket.extend(bars[-240:])
        self._realtime_bars[symbol] = bucket

    def append_realtime_bar(self, bar: Bar) -> None:
        if self.require_real_data:
            self._validate_bar(bar)
        bucket = self._realtime_bars.setdefault(bar.symbol, deque(maxlen=240))
        if bucket and bucket[-1].timestamp == bar.timestamp:
            bucket[-1] = bar
        else:
            bucket.append(bar)

    def realtime_bar_count(self, symbol: str) -> int:
        return len(self._realtime_bars.get(symbol, ()))

    def realtime_bars_snapshot(self, symbol: str) -> list[Bar]:
        return list(self._realtime_bars.get(symbol, ()))

    def _fresh_realtime_quote(self, symbol: str) -> Quote | None:
        quote = self._realtime_quotes.get(symbol)
        if quote is None:
            return None
        if self.require_real_data:
            self._validate_quote(quote)
        age = (datetime.now(tz=UTC) - quote.timestamp.astimezone(UTC)).total_seconds()
        if age > self.settings.nancy_paper_stale_quote_seconds:
            return None
        return quote

    async def get_quotes_bulk(self, symbols: list[str]) -> dict[str, Quote]:
        """Fetch one latest-quote snapshot for many symbols, preferring the WebSocket cache."""
        if not symbols:
            return {}

        quotes = {
            symbol: cached
            for symbol in symbols
            if (cached := self._fresh_realtime_quote(symbol)) is not None
        }
        missing = [symbol for symbol in symbols if symbol not in quotes]
        if not missing:
            return quotes

        headers = self._headers()
        if headers:
            try:
                async with httpx.AsyncClient(
                    base_url=self.settings.alpaca_market_data_base_url,
                    timeout=8,
                    transport=self._transport,
                ) as client:
                    response = await client.get(
                        "/v2/stocks/quotes/latest",
                        params={
                            "symbols": ",".join(missing),
                            "feed": self.settings.nancy_realtime_market_data_feed,
                        },
                        headers=headers,
                    )
                    response.raise_for_status()
                    payload = response.json().get("quotes", {})
                for symbol in missing:
                    item = payload.get(symbol, {})
                    bid = float(item.get("bp") or 0)
                    ask = float(item.get("ap") or 0)
                    if bid and ask:
                        quote = Quote(
                            symbol=symbol,
                            bid=bid,
                            ask=ask,
                            last=round((bid + ask) / 2, 4),
                            # Latest quote messages do not contain daily/average volume.
                            volume=0 if self.require_real_data else 250_000,
                            avg_volume=0 if self.require_real_data else 500_000,
                            timestamp=self._parse_market_timestamp(item.get("t")),
                        )
                        quotes[symbol] = quote
                        self.update_realtime_quote(quote)
            except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as exc:
                if self.require_real_data:
                    raise self._unavailable(
                        f"Alpaca quotes request failed ({exc.__class__.__name__})"
                    ) from None

        for symbol in missing:
            if symbol not in quotes:
                if self.require_real_data:
                    raise self._unavailable(f"Alpaca quote missing or invalid for {symbol}")
                quotes[symbol] = self._demo_quote(symbol)
        return quotes

    async def get_quote(self, symbol: str) -> Quote:
        cached = self._fresh_realtime_quote(symbol)
        if cached is not None:
            return cached
        quotes = await self.get_quotes_bulk([symbol])
        if symbol in quotes:
            return quotes[symbol]
        if self.require_real_data:
            raise self._unavailable(f"Alpaca quote missing for {symbol}")
        return self._demo_quote(symbol)

    async def get_bars(self, symbol: str, timeframe: str = "1Min", limit: int = 60) -> list[Bar]:
        cached = list(self._realtime_bars.get(symbol, ()))
        if timeframe == "1Min" and len(cached) >= limit:
            return cached[-limit:]

        bars = await self._get_bars_rest(symbol, timeframe=timeframe, limit=limit)
        if bars:
            if timeframe == "1Min":
                combined = bars + [
                    bar
                    for bar in cached
                    if not bars or bar.timestamp > bars[-1].timestamp
                ]
                self.seed_realtime_bars(symbol, combined)
                return list(self._realtime_bars[symbol])[-limit:]
            return bars
        if cached:
            return cached[-limit:]
        return self._demo_bars(symbol, limit)

    async def _get_bars_rest(
        self,
        symbol: str,
        timeframe: str = "1Min",
        limit: int = 60,
    ) -> list[Bar]:
        headers = self._headers()
        if headers:
            try:
                async with httpx.AsyncClient(
                    base_url=self.settings.alpaca_market_data_base_url,
                    timeout=8,
                    transport=self._transport,
                ) as client:
                    params = {
                        "timeframe": timeframe,
                        "limit": limit,
                        "feed": self.settings.nancy_realtime_market_data_feed,
                    }
                    if self.require_real_data:
                        params["sort"] = "desc"
                        # Include the prior real session across UTC midnight,
                        # weekends and ordinary exchange holidays. Preserve the
                        # actual timestamps so stale-data checks still apply.
                        params["start"] = (datetime.now(tz=UTC) - timedelta(days=7)).isoformat()
                    response = await client.get(
                        f"/v2/stocks/{symbol}/bars",
                        params=params,
                        headers=headers,
                    )
                    response.raise_for_status()
                    payload = response.json().get("bars", [])
                    if payload:
                        bars = [
                            Bar(
                                symbol=symbol,
                                timestamp=self._parse_market_timestamp(item["t"]),
                                open=float(item["o"]),
                                high=float(item["h"]),
                                low=float(item["l"]),
                                close=float(item["c"]),
                                volume=int(item["v"]),
                            )
                            for item in payload
                        ]
                        if self.require_real_data:
                            for bar in bars:
                                self._validate_bar(bar)
                        return sorted(bars, key=lambda bar: bar.timestamp)
            except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as exc:
                if self.require_real_data:
                    raise self._unavailable(
                        f"Alpaca bars request failed ({exc.__class__.__name__})"
                    ) from None
        if self.require_real_data:
            raise self._unavailable(f"Alpaca returned no bars for {symbol}")
        return []

    async def entitlement_test(self) -> DataCapability:
        return await self.capability()

    def _parse_market_timestamp(self, value: str | None) -> datetime:
        if not value:
            if self.require_real_data:
                raise self._unavailable("source timestamp missing")
            return datetime.now(tz=UTC)
        try:
            parsed = datetime.fromisoformat(value)
        except (ValueError, TypeError):
            if self.require_real_data:
                raise self._unavailable("invalid source timestamp") from None
            raise
        if parsed.tzinfo is None:
            if self.require_real_data:
                raise self._unavailable("source timestamp timezone missing")
            return parsed.replace(tzinfo=UTC)
        if self.require_real_data:
            self._validate_timestamp(parsed)
        return parsed

    def _validate_timestamp(self, value: datetime) -> None:
        if value.tzinfo is None or value.utcoffset() is None:
            raise self._unavailable("source timestamp timezone missing")
        if value > datetime.now(tz=UTC) + timedelta(seconds=5):
            raise self._unavailable("source timestamp is in the future")

    def _validate_quote(self, quote: Quote) -> None:
        self._validate_timestamp(quote.timestamp)
        if (
            not all(isfinite(value) and value > 0 for value in (quote.bid, quote.ask, quote.last))
            or quote.ask < quote.bid
            or quote.volume < 0
            or quote.avg_volume < 0
        ):
            raise self._unavailable("invalid quote prices or volume")

    def _validate_bar(self, bar: Bar) -> None:
        self._validate_timestamp(bar.timestamp)
        if (
            not all(isfinite(value) and value > 0 for value in (bar.open, bar.high, bar.low, bar.close))
            or not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high
            or bar.volume < 0
        ):
            raise self._unavailable("invalid bar OHLC or volume")

    def _demo_quote(self, symbol: str) -> Quote:
        if self.require_real_data:
            raise self._unavailable("synthetic quotes forbidden")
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
        if self.require_real_data:
            raise self._unavailable("synthetic bars forbidden")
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
        headers = self._headers()
        if headers:
            try:
                async with httpx.AsyncClient(
                    base_url=self.settings.alpaca_paper_base_url,
                    timeout=15,
                ) as client:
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
            except httpx.HTTPError:
                pass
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
            async with httpx.AsyncClient(
                base_url=self.settings.alpaca_market_data_base_url,
                timeout=10,
            ) as client:
                equities = await client.get("/v2/stocks/SPY/quotes/latest", headers=headers)
                options = await client.get("/v1beta1/options/snapshots/SPY", headers=headers)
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
