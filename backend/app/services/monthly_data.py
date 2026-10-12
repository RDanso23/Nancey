"""Read-only licensed-data acquisition. No Trading API endpoints or order methods."""

import asyncio
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx

from app.domain.monthly import HistoricalEvent

DATA_HOST = "https://data.alpaca.markets"


class AlpacaHistoricalReader:
    def __init__(self, settings, client=None):
        self.configured = settings.is_paper_configured
        self.headers = {"APCA-API-KEY-ID": settings.alpaca_paper_api_key.get_secret_value() if settings.alpaca_paper_api_key else "", "APCA-API-SECRET-KEY": settings.alpaca_paper_secret_key.get_secret_value() if settings.alpaca_paper_secret_key else ""}
        self.client = client

    async def rows(self, symbol, kind, start, end, feed="sip", all_pages=True):
        if not self.configured:
            raise RuntimeError("Local market-data credentials unavailable; no demo fallback")
        if kind not in {"bars", "quotes", "trades"} or feed not in {"sip", "iex"}:
            raise ValueError("Only historical equity market-data GETs are permitted")
        url = f"{DATA_HOST}/v2/stocks/{quote(symbol, safe='')}/{kind}"
        params = {"start": start.isoformat(), "end": end.isoformat(), "feed": feed, "limit": 10000 if all_pages else 1, "sort": "asc"}
        if kind == "bars":
            params.update(timeframe="1Min", adjustment="raw")
        seen, result = set(), []
        own_client = self.client is None
        client = self.client or httpx.AsyncClient(timeout=45, follow_redirects=False)
        try:
            while True:
                response = await client.get(url, headers=self.headers, params=params)
                if response.status_code != 200:
                    raise RuntimeError(f"Historical {kind} HTTP {response.status_code}; source unavailable")
                body = response.json()
                result.extend(body.get(kind) or [])
                token = body.get("next_page_token")
                if not token or not all_pages:
                    return result
                if token in seen:
                    raise RuntimeError("Historical pagination repeated; incomplete tape")
                seen.add(token)
                params["page_token"] = token
                await asyncio.sleep(.31)
        finally:
            if own_client:
                await client.aclose()

    @staticmethod
    def event(symbol, kind, row):
        at = datetime.fromisoformat(row["t"])
        if kind == "quotes":
            # Sizes need a supplier-verified round-lot conversion for September 2026.
            # Keep raw sizes, never silently guess units from current stock prices.
            payload = {"bid": row["bp"], "ask": row["ap"], "raw_bid_size": row["bs"], "raw_ask_size": row["as"], "conditions": row.get("c", [])}
            return HistoricalEvent(kind="quote", symbol=symbol, timestamp=at, available_at=at, payload=payload)
        if kind == "trades":
            return HistoricalEvent(kind="trade", symbol=symbol, timestamp=at, available_at=at, payload={"price": row["p"], "size": row["s"], "conditions": row.get("c", []), "trade_id": row.get("i")})
        return HistoricalEvent(kind="bar", symbol=symbol, timestamp=at, available_at=at + timedelta(minutes=1), payload={"open": row["o"], "high": row["h"], "low": row["l"], "close": row["c"], "volume": row["v"], "availability_proven": False})

    async def probe(self, sessions, symbols):
        report = {"source": "alpaca", "feed": "sip", "checked_at": datetime.now(UTC).isoformat(), "credentials_available": self.configured, "coverage": [], "complete_archive": False, "status": "INCOMPLETE", "missing": ["Complete quote/trade tape (this is a limited availability probe, not a full download)", "Supplier-verified historical quote size units", "As-of bar revision/availability history", "Historical halt/corporate-action coverage", "Historical production screener/universe snapshots", "Matching pre-period frozen model evidence"]}
        report["missing"].append("As-of production daily/previous-session snapshot volume inputs")
        if not self.configured:
            report["coverage"] = [{"date": day["date"], "symbol": symbol, "bars": "UNAVAILABLE_CREDENTIALS", "quotes": "UNAVAILABLE_CREDENTIALS", "trades": "UNAVAILABLE_CREDENTIALS"} for day in sessions for symbol in symbols]
            return report
        for session in sessions:
            for symbol in symbols:
                item = {"date": session["date"], "symbol": symbol}
                for kind in ("bars", "quotes", "trades"):
                    try:
                        rows = await self.rows(symbol, kind, session["open"], session["close"], all_pages=False)
                        item[kind] = "sample_available" if rows else "NO_DATA"
                        item[kind + "_timestamp"] = rows[0]["t"] if rows else None
                    except (RuntimeError, httpx.HTTPError, ValueError) as exc:
                        item[kind] = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
                    await asyncio.sleep(.31)
                report["coverage"].append(item)
        return report
