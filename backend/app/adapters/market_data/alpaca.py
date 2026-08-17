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

    @property
    def _demo_enabled(self) -> bool:
        return self.settings.nancy_paper_market_data_source == "demo"

    @property
    def _feed(self) -> str:
        return "iex"

    @property
    def provenance_source(self) -> str:
        return "market_data:explicit_demo" if self._demo_enabled else f"market_data:alpaca_{self._feed}"

    def _headers(self, *, required: bool = False) -> dict[str, str] | None:
        if not self.settings.alpaca_paper_api_key or not self.settings.alpaca_paper_secret_key:
            if required:
                raise RuntimeError(
                    "Real paper market data requires ALPACA_PAPER_API_KEY and "
                    "ALPACA_PAPER_SECRET_KEY; demo fallback is disabled."
                )
            return None
        return {
            "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value(),
        }

    async def capability(self) -> DataCapability:
        if self._demo_enabled:
            return DataCapability(
                mode=MarketDataMode.BASIC,
                full_consolidated_equities=False,
                real_time_options=False,
                full_market_scanner=False,
                status_label="Demo",
                message="Explicit demo market-data mode active; no real prices are being claimed.",
            )
        configured = self.settings.is_paper_configured
        return DataCapability(
            mode=MarketDataMode.BASIC,
            full_consolidated_equities=False,
            real_time_options=False,
            full_market_scanner=False,
            status_label="Active" if configured else "Inactive",
            message=(
                "Real Alpaca IEX paper market data configured; requests fail closed on missing or invalid data."
                if configured
                else "Real Alpaca paper market data selected but credentials are not configured."
            ),
        )

    async def list_tradable_symbols(self) -> list[str]:
        return DEFAULT_SYMBOLS

    async def get_quote(self, symbol: str) -> Quote:
        if self._demo_enabled:
            return self._demo_quote(symbol)
        headers = self._headers(required=True)
        assert headers is not None
        try:
            async with httpx.AsyncClient(
                base_url=self.settings.alpaca_market_data_base_url,
                timeout=8,
            ) as client:
                response = await client.get(
                    f"/v2/stocks/{symbol}/snapshot",
                    params={"feed": self._feed},
                    headers=headers,
                )
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Real Alpaca paper quote request failed for {symbol}; demo fallback is disabled."
            ) from exc

        latest_quote = payload.get("latestQuote") or {}
        latest_trade = payload.get("latestTrade") or {}
        minute_bar = payload.get("minuteBar") or {}
        daily_bar = payload.get("dailyBar") or {}
        previous_daily_bar = payload.get("prevDailyBar") or {}
        bid = float(latest_quote.get("bp") or 0)
        ask = float(latest_quote.get("ap") or 0)
        last = float(latest_trade.get("p") or minute_bar.get("c") or 0)
        if not last and bid > 0 and ask > 0:
            last = (bid + ask) / 2
        if bid <= 0 or ask <= 0 or last <= 0:
            raise RuntimeError(
                f"Real Alpaca paper quote for {symbol} was missing a valid bid/ask/last; "
                "demo fallback is disabled."
            )
        timestamp_value = (
            latest_quote.get("t") or latest_trade.get("t") or minute_bar.get("t")
        )
        timestamp = self._parse_timestamp(timestamp_value)
        volume = int(daily_bar.get("v") or minute_bar.get("v") or 1)
        avg_volume = int(previous_daily_bar.get("v") or volume or 1)
        return Quote(
            symbol=symbol,
            bid=bid,
            ask=ask,
            last=last,
            volume=max(1, volume),
            avg_volume=max(1, avg_volume),
            timestamp=timestamp,
        )

    async def get_bars(
        self,
        symbol: str,
        timeframe: str = "1Min",
        limit: int = 60,
    ) -> list[Bar]:
        if self._demo_enabled:
            return self._demo_bars(symbol, limit)
        headers = self._headers(required=True)
        assert headers is not None
        try:
            async with httpx.AsyncClient(
                base_url=self.settings.alpaca_market_data_base_url,
                timeout=8,
            ) as client:
                response = await client.get(
                    f"/v2/stocks/{symbol}/bars",
                    params={"timeframe": timeframe, "limit": limit, "feed": self._feed},
                    headers=headers,
                )
                response.raise_for_status()
                payload = response.json().get("bars", [])
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Real Alpaca paper bars request failed for {symbol}; demo fallback is disabled."
            ) from exc
        if not payload:
            raise RuntimeError(
                f"Real Alpaca paper bars returned no data for {symbol}; demo fallback is disabled."
            )
        try:
            return [
                Bar(
                    symbol=symbol,
                    timestamp=self._parse_timestamp(item["t"]),
                    open=float(item["o"]),
                    high=float(item["h"]),
                    low=float(item["l"]),
                    close=float(item["c"]),
                    volume=int(item["v"]),
                )
                for item in payload
            ]
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(
                f"Real Alpaca paper bars contained invalid data for {symbol}; demo fallback is disabled."
            ) from exc

    async def entitlement_test(self) -> DataCapability:
        if self._demo_enabled:
            return await self.capability()
        try:
            await self.get_quote("SPY")
        except RuntimeError as exc:
            return DataCapability(
                mode=MarketDataMode.BASIC,
                status_label="Inactive",
                message=str(exc),
            )
        return await self.capability()

    def _parse_timestamp(self, value: object) -> datetime:
        if not value:
            return datetime.now(tz=UTC)
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)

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
    @property
    def _demo_enabled(self) -> bool:
        return False

    @property
    def _feed(self) -> str:
        return "sip"

    async def capability(self) -> DataCapability:
        configured = self.settings.is_paper_configured
        return DataCapability(
            mode=MarketDataMode.FULL_MARKET,
            full_consolidated_equities=configured,
            real_time_options=False,
            full_market_scanner=configured,
            status_label="Configured" if configured else "Inactive",
            message=(
                "Full-market SIP equities selected. Options remain unavailable until actual option-contract support is connected."
                if configured
                else "Full-market SIP mode requires Alpaca paper credentials."
            ),
        )

    async def list_tradable_symbols(self) -> list[str]:
        headers = self._headers(required=True)
        assert headers is not None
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
        except httpx.HTTPError as exc:
            raise RuntimeError(
                "Full-market tradable-symbol request failed; demo fallback is disabled."
            ) from exc
        if not symbols:
            raise RuntimeError(
                "Full-market tradable-symbol request returned no assets; demo fallback is disabled."
            )
        return symbols

    async def entitlement_test(self) -> DataCapability:
        headers = self._headers()
        if not headers:
            return DataCapability(
                mode=MarketDataMode.FULL_MARKET,
                status_label="Inactive",
                message="Alpaca credentials are required before SIP entitlement testing.",
            )
        try:
            async with httpx.AsyncClient(
                base_url=self.settings.alpaca_market_data_base_url,
                timeout=10,
            ) as client:
                equities = await client.get(
                    "/v2/stocks/SPY/snapshot",
                    params={"feed": "sip"},
                    headers=headers,
                )
            equities_ok = equities.status_code < 400
            return DataCapability(
                mode=MarketDataMode.FULL_MARKET,
                full_consolidated_equities=equities_ok,
                real_time_options=False,
                full_market_scanner=equities_ok,
                status_label="Active" if equities_ok else "Inactive",
                message=(
                    "SIP equities entitlement verified. Options are intentionally unavailable until contract-level support is connected."
                    if equities_ok
                    else f"SIP equities entitlement failed with HTTP {equities.status_code}."
                ),
            )
        except httpx.HTTPError as exc:
            return DataCapability(
                mode=MarketDataMode.FULL_MARKET,
                status_label="Inactive",
                message=f"Full-market entitlement test failed: {exc.__class__.__name__}",
            )


class FutureDataProvider(AlpacaBasicProvider):
    pass
