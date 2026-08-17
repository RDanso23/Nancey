from datetime import UTC, datetime, timedelta
from math import sin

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


class AlpacaBasicProvider(MarketDataProvider):
    def __init__(self, settings: Settings):
        self.settings = settings

    def _headers(self) -> dict[str, str] | None:
        if not self.settings.alpaca_paper_api_key or not self.settings.alpaca_paper_secret_key:
            return None
        return {
            "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value(),
        }

    async def capability(self) -> DataCapability:
        return DataCapability(
            mode=MarketDataMode.BASIC,
            full_consolidated_equities=False,
            real_time_options=False,
            full_market_scanner=False,
            status_label="Active",
            message="Basic data mode active. Whole-market and real-time options visibility are limited.",
        )

    async def list_tradable_symbols(self) -> list[str]:
        return DEFAULT_SYMBOLS

    async def get_quote(self, symbol: str) -> Quote:
        headers = self._headers()
        if headers:
            try:
                async with httpx.AsyncClient(
                    base_url=self.settings.alpaca_market_data_base_url, timeout=8
                ) as client:
                    response = await client.get(f"/v2/stocks/{symbol}/quotes/latest", headers=headers)
                    response.raise_for_status()
                    quote = response.json().get("quote", {})
                    bid = float(quote.get("bp") or 0)
                    ask = float(quote.get("ap") or 0)
                    if bid and ask:
                        return Quote(
                            symbol=symbol,
                            bid=bid,
                            ask=ask,
                            last=round((bid + ask) / 2, 2),
                            volume=250_000,
                            avg_volume=500_000,
                        )
            except httpx.HTTPError as exc:
                raise RuntimeError(
                    f"Alpaca real quote request failed for {symbol}; demo fallback is disabled when credentials are configured."
                ) from exc
            raise RuntimeError(
                f"Alpaca real quote response for {symbol} did not contain a usable bid/ask; demo fallback is disabled."
            )
        return self._demo_quote(symbol)

    async def get_bars(self, symbol: str, timeframe: str = "1Min", limit: int = 60) -> list[Bar]:
        headers = self._headers()
        if headers:
            try:
                async with httpx.AsyncClient(
                    base_url=self.settings.alpaca_market_data_base_url, timeout=8
                ) as client:
                    response = await client.get(
                        f"/v2/stocks/{symbol}/bars",
                        params={"timeframe": timeframe, "limit": limit, "feed": "iex"},
                        headers=headers,
                    )
                    response.raise_for_status()
                    payload = response.json().get("bars", [])
                    if payload:
                        return [
                            Bar(
                                symbol=symbol,
                                timestamp=datetime.fromisoformat(item["t"]),
                                open=float(item["o"]),
                                high=float(item["h"]),
                                low=float(item["l"]),
                                close=float(item["c"]),
                                volume=int(item["v"]),
                            )
                            for item in payload
                        ]
            except httpx.HTTPError as exc:
                raise RuntimeError(
                    f"Alpaca real bars request failed for {symbol}; demo fallback is disabled when credentials are configured."
                ) from exc
            raise RuntimeError(
                f"Alpaca real bars response for {symbol} was empty; demo fallback is disabled."
            )
        return self._demo_bars(symbol, limit)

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
