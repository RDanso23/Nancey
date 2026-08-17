import asyncio
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

import httpx

from app.adapters.market_data.alpaca import DEFAULT_SYMBOLS
from app.adapters.market_data.http_resilience import alpaca_request_gate
from app.adapters.market_data.news_streaming import AlpacaLiveNewsHub
from app.config import Settings
from app.domain.enums import SignalDirection

MATERIAL_POSITIVE = {
    "beats",
    "beat estimates",
    "raises guidance",
    "raised guidance",
    "record revenue",
    "approval",
    "approved",
    "contract award",
    "wins contract",
    "buyback",
    "repurchase",
    "acquisition",
    "partnership",
}
MATERIAL_NEGATIVE = {
    "misses",
    "missed estimates",
    "cuts guidance",
    "lowered guidance",
    "offering",
    "secondary offering",
    "investigation",
    "subpoena",
    "bankruptcy",
    "recall",
    "downgrade",
}
MATERIAL_NEUTRAL = {
    "earnings",
    "revenue",
    "guidance",
    "fda",
    "merger",
    "acquire",
    "contract",
    "sec",
    "8-k",
    "10-q",
    "10-k",
}


@dataclass(slots=True)
class EvidenceItem:
    source: str
    timestamp: datetime
    headline: str
    url: str | None = None
    score: int = 0
    direction: int = 0


@dataclass(slots=True)
class OptionResearchSnapshot:
    contract_symbol: str | None = None
    option_type: str | None = None
    expiration_date: date | None = None
    strike_price: float | None = None
    last_price: float | None = None
    volume: int = 0
    timestamp: datetime | None = None
    score: int = 0
    execution_quote_available: bool = False
    source: str = "unavailable"


@dataclass(slots=True)
class PublicMarketEvidence:
    symbol: str
    as_of: datetime
    news_score: int = 0
    catalyst_score: int = 0
    earnings_score: int = 0
    sec_score: int = 0
    macro_risk_score: int = 0
    news_verified: bool = False
    sec_verified: bool = False
    macro_verified: bool = False
    option_snapshot: OptionResearchSnapshot = field(default_factory=OptionResearchSnapshot)
    items: list[EvidenceItem] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)


class PublicEvidenceEngine:
    """Point-in-time public evidence for live and replay research.

    Evidence is always filtered to timestamps <= the provider clock. Same-day SEC filings are
    intentionally excluded because the submissions JSON does not expose the acceptance time;
    this prevents a filing from being used before it was actually disseminated.
    """

    def __init__(self, settings: Settings, market_data) -> None:
        self.settings = settings
        self.market_data = market_data
        self._lock = asyncio.Lock()
        self._session_news_cache: dict[date, list[dict]] = {}
        self._live_news_cache: dict[str, tuple[datetime, list[dict]]] = {}
        self._ticker_to_cik: dict[str, str] | None = None
        self._sec_cache: dict[str, tuple[datetime, dict]] = {}
        self._macro_cache: dict[date, tuple[int, bool]] = {}
        self._option_cache: dict[tuple[str, str, str], OptionResearchSnapshot] = {}
        self.live_news = AlpacaLiveNewsHub(settings)
        self.news_feed_verified = False
        self.news_feed_failures = 0
        self.sec_feed_verified = False
        self.macro_feed_verified = False
        self.option_research_verified = False

    async def for_symbol(
        self,
        symbol: str,
        *,
        direction: SignalDirection = SignalDirection.LONG,
        underlying_price: float | None = None,
    ) -> PublicMarketEvidence:
        as_of = self._as_of()
        evidence = PublicMarketEvidence(symbol=symbol, as_of=as_of)
        if not self.settings.is_paper_configured:
            evidence.limitations.append("Alpaca credentials unavailable; public news/options evidence disabled")
            return evidence

        news = await self._news_for_symbol(symbol, as_of)
        self._score_news(evidence, news, as_of)

        sec_item = await self._latest_prior_sec_filing(symbol, as_of)
        if sec_item:
            evidence.items.append(sec_item)
            evidence.sec_verified = True
            evidence.sec_score = sec_item.score
        else:
            evidence.limitations.append(
                "No point-in-time SEC filing used; same-day filings require exact acceptance-time data"
            )

        macro_score, macro_verified = await self._prior_day_macro_risk(as_of)
        evidence.macro_risk_score = macro_score
        evidence.macro_verified = macro_verified
        if not macro_verified:
            evidence.limitations.append("FRED/ALFRED prior-day macro vintage unavailable")

        if underlying_price and underlying_price > 0:
            evidence.option_snapshot = await self._option_research(
                symbol, direction, underlying_price, as_of
            )
        return evidence

    def _as_of(self) -> datetime:
        current_time = getattr(self.market_data, "current_time", None)
        if callable(current_time):
            value = current_time()
            return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
        return datetime.now(tz=UTC)

    async def _news_for_symbol(self, symbol: str, as_of: datetime) -> list[dict]:
        replay_date = getattr(self.market_data, "replay_date", None)
        if isinstance(replay_date, date):
            if replay_date not in self._session_news_cache:
                async with self._lock:
                    if replay_date not in self._session_news_cache:
                        self._session_news_cache[replay_date] = await self._load_replay_day_news(
                            replay_date
                        )
            return [
                item
                for item in self._session_news_cache[replay_date]
                if symbol in {str(value).upper() for value in item.get("symbols", [])}
                and self._news_timestamp(item) <= as_of
            ]

        await self.live_news.start([symbol])
        streamed = self.live_news.items_for(
            symbol,
            as_of=as_of,
            lookback_minutes=self.settings.nancy_replay_news_lookback_minutes,
        )
        cached = self._live_news_cache.get(symbol)
        now = datetime.now(tz=UTC)
        if cached and (now - cached[0]).total_seconds() < 30:
            rest_items = [
                item for item in cached[1] if self._news_timestamp(item) <= as_of
            ]
        else:
            start = as_of - timedelta(
                minutes=self.settings.nancy_replay_news_lookback_minutes
            )
            rest_items = await self._request_news([symbol], start, as_of)
            self._live_news_cache[symbol] = (now, rest_items)
        merged: dict[str, dict] = {}
        for item in [*rest_items, *streamed]:
            key = str(
                item.get("id")
                or f"{self._news_timestamp(item).isoformat()}:{item.get('headline', '')}"
            )
            merged[key] = item
        return sorted(merged.values(), key=self._news_timestamp)

    async def _load_replay_day_news(self, replay_date: date) -> list[dict]:
        bounds = self.market_data.session_bounds(replay_date)
        if not bounds:
            return []
        open_time, close_time = bounds
        start = open_time - timedelta(minutes=self.settings.nancy_replay_news_lookback_minutes)
        return await self._request_news(DEFAULT_SYMBOLS, start, close_time)

    async def _request_news(
        self, symbols: list[str], start: datetime, end: datetime
    ) -> list[dict]:
        headers = self._alpaca_headers()
        if not headers:
            return []
        params: dict[str, str | int] = {
            "symbols": ",".join(symbols),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "sort": "asc",
            "limit": 50,
            "include_content": "false",
        }
        items: list[dict] = []
        page_token: str | None = None
        try:
            async with httpx.AsyncClient(
                base_url=self.settings.alpaca_market_data_base_url, timeout=15
            ) as client:
                for _ in range(20):
                    request_params = dict(params)
                    if page_token:
                        request_params["page_token"] = page_token
                    response = await alpaca_request_gate.get(
                        client, "/v1beta1/news", params=request_params, headers=headers
                    )
                    response.raise_for_status()
                    payload = response.json()
                    page = payload.get("news") or []
                    if not isinstance(page, list):
                        raise TypeError("Alpaca news response had an unexpected format")
                    items.extend(item for item in page if isinstance(item, dict))
                    page_token = payload.get("next_page_token")
                    if not page_token:
                        break
        except httpx.HTTPError:
            self.news_feed_failures += 1
            raise
        self.news_feed_verified = True
        return items

    def _score_news(
        self, evidence: PublicMarketEvidence, news: list[dict], as_of: datetime
    ) -> None:
        scored: list[EvidenceItem] = []
        for item in news:
            timestamp = self._news_timestamp(item)
            if timestamp > as_of:
                continue
            headline = str(item.get("headline") or "").strip()
            summary = str(item.get("summary") or "").strip()
            text = f"{headline} {summary}".lower()
            material_hits = sum(term in text for term in MATERIAL_NEUTRAL)
            positive_hits = sum(term in text for term in MATERIAL_POSITIVE)
            negative_hits = sum(term in text for term in MATERIAL_NEGATIVE)
            if not (material_hits or positive_hits or negative_hits):
                continue
            age_minutes = max(0.0, (as_of - timestamp).total_seconds() / 60)
            freshness = max(0.25, 1.0 - age_minutes / max(1, self.settings.nancy_replay_news_lookback_minutes))
            raw = min(100, 42 + material_hits * 8 + (positive_hits + negative_hits) * 12)
            direction = 1 if positive_hits > negative_hits else -1 if negative_hits > positive_hits else 0
            scored.append(
                EvidenceItem(
                    source=f"alpaca_news:{item.get('source') or 'public'}",
                    timestamp=timestamp,
                    headline=headline or summary[:160],
                    url=str(item.get("url") or "") or None,
                    score=max(0, min(100, round(raw * freshness))),
                    direction=direction,
                )
            )
        evidence.items.extend(scored)
        if not scored:
            return
        evidence.news_verified = True
        evidence.news_score = max(item.score for item in scored)
        material = [item for item in scored if item.score >= 55]
        evidence.catalyst_score = max((item.score for item in material), default=0)
        earnings = [item for item in scored if "earn" in item.headline.lower() or "guidance" in item.headline.lower()]
        evidence.earnings_score = max((item.score for item in earnings), default=0)

    async def _latest_prior_sec_filing(
        self, symbol: str, as_of: datetime
    ) -> EvidenceItem | None:
        user_agent = (self.settings.sec_user_agent or "").strip()
        if not user_agent or "contact@example.com" in user_agent:
            return None
        cik = await self._cik_for_symbol(symbol, user_agent)
        if not cik:
            return None
        cached = self._sec_cache.get(cik)
        now = datetime.now(tz=UTC)
        if cached and (now - cached[0]).total_seconds() < 300:
            payload = cached[1]
        else:
            headers = {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
            async with httpx.AsyncClient(timeout=12, headers=headers) as client:
                response = await client.get(f"https://data.sec.gov/submissions/CIK{cik}.json")
                response.raise_for_status()
                payload = response.json()
                self.sec_feed_verified = True
            self._sec_cache[cik] = (now, payload)
        recent = (payload.get("filings") or {}).get("recent") or {}
        forms = recent.get("form") or []
        filing_dates = recent.get("filingDate") or []
        accessions = recent.get("accessionNumber") or []
        for form, filing_date, accession in zip(forms, filing_dates, accessions, strict=False):
            try:
                filed = date.fromisoformat(str(filing_date))
            except ValueError:
                continue
            # A date-only submissions record is safe only after that filing date has passed.
            if filed >= as_of.date():
                continue
            if str(form) not in {"8-K", "10-Q", "10-K", "6-K", "20-F", "40-F"}:
                continue
            timestamp = datetime.combine(filed, datetime.max.time(), tzinfo=UTC)
            score = 70 if str(form) in {"8-K", "6-K"} else 55
            return EvidenceItem(
                source="sec_edgar",
                timestamp=timestamp,
                headline=f"SEC {form} filing {accession}",
                score=score,
                direction=0,
            )
        return None

    async def _cik_for_symbol(self, symbol: str, user_agent: str) -> str | None:
        if self._ticker_to_cik is None:
            async with self._lock:
                if self._ticker_to_cik is None:
                    headers = {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
                    async with httpx.AsyncClient(timeout=12, headers=headers) as client:
                        response = await client.get("https://www.sec.gov/files/company_tickers.json")
                        response.raise_for_status()
                        payload = response.json()
                    self._ticker_to_cik = {
                        str(item.get("ticker") or "").upper(): str(item.get("cik_str") or "").zfill(10)
                        for item in payload.values()
                        if isinstance(item, dict)
                    }
        return self._ticker_to_cik.get(symbol.upper()) if self._ticker_to_cik else None

    async def _prior_day_macro_risk(self, as_of: datetime) -> tuple[int, bool]:
        if not self.settings.fred_api_key:
            return 0, False
        key = as_of.date()
        if key in self._macro_cache:
            return self._macro_cache[key]
        prior_day = as_of.date() - timedelta(days=1)
        params = {
            "series_id": "VIXCLS",
            "api_key": self.settings.fred_api_key.get_secret_value(),
            "file_type": "json",
            "observation_end": prior_day.isoformat(),
            "realtime_start": as_of.date().isoformat(),
            "realtime_end": as_of.date().isoformat(),
            "sort_order": "desc",
            "limit": 10,
        }
        try:
            async with httpx.AsyncClient(timeout=12) as client:
                response = await client.get(
                    "https://api.stlouisfed.org/fred/series/observations", params=params
                )
                response.raise_for_status()
                observations = response.json().get("observations") or []
                self.macro_feed_verified = True
            value = next(
                (float(item["value"]) for item in observations if item.get("value") not in {None, "."}),
                None,
            )
            if value is None:
                result = (0, False)
            else:
                result = (min(100, max(0, round((value - 12) * 4))), True)
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            result = (0, False)
        self._macro_cache[key] = result
        return result

    async def _option_research(
        self,
        symbol: str,
        direction: SignalDirection,
        underlying_price: float,
        as_of: datetime,
    ) -> OptionResearchSnapshot:
        option_type = "put" if direction in {SignalDirection.SHORT, SignalDirection.LONG_PUT} else "call"
        mode = "replay" if isinstance(getattr(self.market_data, "replay_date", None), date) else "live"
        cache_key = (symbol, option_type, f"{mode}:{as_of.date().isoformat()}")
        cached = self._option_cache.get(cache_key)
        if cached:
            return cached
        try:
            if mode == "live":
                snapshot = await self._live_option_chain(symbol, option_type, underlying_price, as_of)
            else:
                snapshot = await self._historical_option_research(
                    symbol, option_type, underlying_price, as_of
                )
        except (httpx.HTTPError, KeyError, TypeError, ValueError, RuntimeError):
            snapshot = OptionResearchSnapshot(source="unavailable")
        self.option_research_verified = (
            self.option_research_verified or snapshot.source.startswith("alpaca_")
        )
        self._option_cache[cache_key] = snapshot
        return snapshot

    async def _live_option_chain(
        self, symbol: str, option_type: str, underlying_price: float, as_of: datetime
    ) -> OptionResearchSnapshot:
        headers = self._alpaca_headers()
        if not headers:
            return OptionResearchSnapshot(source="unavailable")
        params = {
            "feed": self.settings.nancy_replay_option_feed,
            "type": option_type,
            "strike_price_gte": round(underlying_price * 0.97, 2),
            "strike_price_lte": round(underlying_price * 1.03, 2),
            "expiration_date_gte": (as_of.date() + timedelta(days=7)).isoformat(),
            "expiration_date_lte": (as_of.date() + timedelta(days=45)).isoformat(),
            "limit": 100,
        }
        async with httpx.AsyncClient(
            base_url=self.settings.alpaca_market_data_base_url, timeout=12
        ) as client:
            response = await alpaca_request_gate.get(
                client, f"/v1beta1/options/snapshots/{symbol}", params=params, headers=headers
            )
            response.raise_for_status()
            snapshots = response.json().get("snapshots") or {}
        best: tuple[float, str, dict] | None = None
        for contract, snap in snapshots.items():
            if not isinstance(snap, dict):
                continue
            quote = snap.get("latestQuote") or {}
            trade = snap.get("latestTrade") or {}
            bid = float(quote.get("bp") or 0)
            ask = float(quote.get("ap") or 0)
            price = float(trade.get("p") or ((bid + ask) / 2 if bid and ask else 0))
            if price <= 0 or bid <= 0 or ask <= 0:
                continue
            spread_pct = (ask - bid) / max(price, 0.01)
            score = max(0.0, 100.0 - spread_pct * 400)
            if best is None or score > best[0]:
                best = (score, contract, snap)
        if not best:
            return OptionResearchSnapshot(source="alpaca_option_chain_no_liquid_contract")
        score, contract, snap = best
        quote = snap.get("latestQuote") or {}
        trade = snap.get("latestTrade") or {}
        timestamp = self._timestamp(quote.get("t") or trade.get("t"))
        return OptionResearchSnapshot(
            contract_symbol=contract,
            option_type=option_type,
            last_price=float(trade.get("p") or 0) or None,
            timestamp=timestamp,
            score=max(0, min(100, round(score))),
            execution_quote_available=bool(quote.get("bp") and quote.get("ap") and timestamp and timestamp <= as_of),
            source=f"alpaca_{self.settings.nancy_replay_option_feed}_option_chain",
        )

    async def _historical_option_research(
        self, symbol: str, option_type: str, underlying_price: float, as_of: datetime
    ) -> OptionResearchSnapshot:
        if as_of.date() < date(2024, 2, 1):
            return OptionResearchSnapshot(source="alpaca_options_unavailable_before_2024_02")
        headers = self._alpaca_headers()
        if not headers:
            return OptionResearchSnapshot(source="unavailable")
        expiration_start = as_of.date() + timedelta(days=7)
        expiration_end = as_of.date() + timedelta(days=45)
        params = {
            "underlying_symbols": symbol,
            "status": "inactive" if as_of < datetime.now(tz=UTC) - timedelta(days=1) else "active",
            "type": option_type,
            "expiration_date_gte": expiration_start.isoformat(),
            "expiration_date_lte": expiration_end.isoformat(),
            "strike_price_gte": round(underlying_price * 0.97, 2),
            "strike_price_lte": round(underlying_price * 1.03, 2),
            "limit": 200,
        }
        async with httpx.AsyncClient(base_url=self.settings.alpaca_paper_base_url, timeout=12) as client:
            response = await alpaca_request_gate.get(
                client, "/v2/options/contracts", params=params, headers=headers
            )
            response.raise_for_status()
            contracts = response.json().get("option_contracts") or []
        if not contracts:
            return OptionResearchSnapshot(source="alpaca_historical_option_contract_unavailable")
        contract = min(
            contracts,
            key=lambda item: abs(float(item.get("strike_price") or underlying_price) - underlying_price),
        )
        contract_symbol = str(contract.get("symbol") or "")
        if not contract_symbol:
            return OptionResearchSnapshot(source="alpaca_historical_option_contract_invalid")
        start = as_of - timedelta(minutes=30)
        params = {
            "symbols": contract_symbol,
            "timeframe": "1Min",
            "start": start.isoformat(),
            "end": as_of.isoformat(),
            "limit": 1000,
            "feed": self.settings.nancy_replay_option_feed,
            "sort": "asc",
        }
        async with httpx.AsyncClient(
            base_url=self.settings.alpaca_market_data_base_url, timeout=12
        ) as client:
            response = await alpaca_request_gate.get(
                client, "/v1beta1/options/bars", params=params, headers=headers
            )
            response.raise_for_status()
            bars = (response.json().get("bars") or {}).get(contract_symbol) or []
        visible = [item for item in bars if self._timestamp(item.get("t")) <= as_of]
        if not visible:
            return OptionResearchSnapshot(
                contract_symbol=contract_symbol,
                option_type=option_type,
                source="alpaca_historical_option_no_visible_bar",
            )
        last = visible[-1]
        timestamp = self._timestamp(last.get("t"))
        volume = int(last.get("v") or 0)
        price = float(last.get("c") or 0)
        score = min(100, max(0, 35 + min(45, volume // 10)))
        return OptionResearchSnapshot(
            contract_symbol=contract_symbol,
            option_type=option_type,
            expiration_date=date.fromisoformat(str(contract.get("expiration_date"))),
            strike_price=float(contract.get("strike_price") or 0) or None,
            last_price=price or None,
            volume=volume,
            timestamp=timestamp,
            score=score,
            # Historical bars/trades are real research data, but not historical BBO execution.
            execution_quote_available=False,
            source=f"alpaca_{self.settings.nancy_replay_option_feed}_historical_option_bars",
        )

    def _alpaca_headers(self) -> dict[str, str] | None:
        if not self.settings.alpaca_paper_api_key or not self.settings.alpaca_paper_secret_key:
            return None
        return {
            "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value(),
        }

    @staticmethod
    def _news_timestamp(item: dict) -> datetime:
        return PublicEvidenceEngine._timestamp(
            item.get("updated_at") or item.get("created_at") or item.get("timestamp")
        )

    @staticmethod
    def _timestamp(value: object) -> datetime:
        parsed = datetime.fromisoformat(str(value))
        return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
