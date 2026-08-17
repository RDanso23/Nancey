from pathlib import Path


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: expected one anchor, found {count}")
    return text.replace(old, new, 1)


def replace_between(text: str, start: str, end: str, replacement: str, label: str) -> str:
    start_index = text.find(start)
    if start_index < 0:
        raise RuntimeError(f"{label}: start marker missing")
    end_index = text.find(end, start_index)
    if end_index < 0:
        raise RuntimeError(f"{label}: end marker missing")
    return text[:start_index] + replacement + text[end_index:]


def patch_replay() -> None:
    path = Path("backend/app/adapters/market_data/replay.py")
    text = path.read_text()
    text = replace_once(
        text,
        "from app.adapters.market_data.base import MarketDataProvider\n",
        "from app.adapters.market_data.base import MarketDataProvider\nfrom app.adapters.market_data.http_resilience import alpaca_request_gate\n",
        "replay resilience import",
    )
    text = replace_once(
        text,
        'response = await client.get("/v2/stocks/quotes", params=params, headers=headers)',
        'response = await alpaca_request_gate.get(client, "/v2/stocks/quotes", params=params, headers=headers)',
        "execution quote resilient get",
    )
    text = replace_once(
        text,
        'response = await client.get("/v2/stocks/bars", params=request_params, headers=headers)',
        'response = await alpaca_request_gate.get(client, "/v2/stocks/bars", params=request_params, headers=headers)',
        "bar resilient get",
    )
    path.write_text(text)


def patch_evidence() -> None:
    path = Path("backend/app/adapters/market_data/evidence.py")
    text = path.read_text()
    text = replace_once(
        text,
        "from app.adapters.market_data.alpaca import DEFAULT_SYMBOLS\n",
        "from app.adapters.market_data.alpaca import DEFAULT_SYMBOLS\nfrom app.adapters.market_data.http_resilience import alpaca_request_gate\nfrom app.adapters.market_data.news_streaming import AlpacaLiveNewsHub\n",
        "evidence resilience imports",
    )
    text = replace_once(
        text,
        "        self._option_cache: dict[tuple[str, str, str], OptionResearchSnapshot] = {}\n",
        "        self._option_cache: dict[tuple[str, str, str], OptionResearchSnapshot] = {}\n        self.live_news = AlpacaLiveNewsHub(settings)\n        self.news_feed_verified = False\n        self.news_feed_failures = 0\n        self.sec_feed_verified = False\n        self.macro_feed_verified = False\n        self.option_research_verified = False\n",
        "evidence status fields",
    )
    text = replace_between(
        text,
        "    async def _news_for_symbol",
        "    async def _load_replay_day_news",
        '''    async def _news_for_symbol(self, symbol: str, as_of: datetime) -> list[dict]:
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

''',
        "live news merge",
    )
    text = replace_between(
        text,
        "    async def _request_news",
        "    def _score_news",
        '''    async def _request_news(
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

''',
        "resilient news method",
    )
    text = replace_once(
        text,
        "                payload = response.json()\n            self._sec_cache[cik] = (now, payload)\n",
        "                payload = response.json()\n                self.sec_feed_verified = True\n            self._sec_cache[cik] = (now, payload)\n",
        "sec feed status",
    )
    text = replace_once(
        text,
        '                observations = response.json().get("observations") or []\n',
        '                observations = response.json().get("observations") or []\n                self.macro_feed_verified = True\n',
        "macro feed status",
    )
    text = replace_once(
        text,
        "        self._option_cache[cache_key] = snapshot\n        return snapshot\n",
        "        self.option_research_verified = (\n            self.option_research_verified or snapshot.source.startswith(\"alpaca_\")\n        )\n        self._option_cache[cache_key] = snapshot\n        return snapshot\n",
        "option research status",
    )
    text = replace_once(
        text,
        'response = await client.get(\n                f"/v1beta1/options/snapshots/{symbol}", params=params, headers=headers\n            )',
        'response = await alpaca_request_gate.get(\n                client, f"/v1beta1/options/snapshots/{symbol}", params=params, headers=headers\n            )',
        "live option resilient get",
    )
    text = replace_once(
        text,
        'response = await client.get("/v2/options/contracts", params=params, headers=headers)',
        'response = await alpaca_request_gate.get(\n                client, "/v2/options/contracts", params=params, headers=headers\n            )',
        "option contract resilient get",
    )
    text = replace_once(
        text,
        'response = await client.get("/v1beta1/options/bars", params=params, headers=headers)',
        'response = await alpaca_request_gate.get(\n                client, "/v1beta1/options/bars", params=params, headers=headers\n            )',
        "option bars resilient get",
    )
    path.write_text(text)


def patch_validation() -> None:
    path = Path("backend/app/domain/validation.py")
    text = path.read_text()
    text = replace_between(
        text,
        "class DataQualityAuditor:\n    def audit_day",
        "    def combine",
        '''class DataQualityAuditor:
    def audit_day(
        self,
        provider: HistoricalReplayProvider,
        journal: list[TradeJournalEntry],
        leakage_events: int = 0,
        evidence_engine=None,
    ) -> DataQualityReport:
        missing_option_chains = 1 if not provider.options_data_available else 0
        substitutions = list(provider.limitations)
        stale_records = sum(
            1
            for entry in journal
            if "DATA_STALE" in {str(code) for code in entry.rejection_reason_codes}
        )
        invalid = leakage_events > 0
        real_historical = provider.historical_data_source != "basic_demo_historical"
        news_available = bool(
            real_historical
            and evidence_engine
            and getattr(evidence_engine, "news_feed_verified", False)
        )
        sec_available = bool(
            real_historical
            and evidence_engine
            and getattr(evidence_engine, "sec_feed_verified", False)
        )
        macro_available = bool(
            real_historical
            and evidence_engine
            and getattr(evidence_engine, "macro_feed_verified", False)
        )
        option_research_available = bool(
            real_historical
            and evidence_engine
            and getattr(evidence_engine, "option_research_verified", False)
        )
        notes: list[str] = []
        if missing_option_chains:
            if option_research_available:
                notes.append(
                    "Historical option contracts/bars were available for research, but point-in-time historical option BBO execution remains unavailable; option trades are not counted."
                )
            else:
                notes.append(
                    "Historical executable option-chain/BBO data unavailable; option results are not counted as actual contract trades."
                )
        if provider.historical_data_source == "basic_demo_historical":
            notes.append(
                "Basic demo historical bars are suitable for pipeline validation, not official profitability claims."
            )
            notes.append(
                "News, SEC filing, and macro replay feeds are not connected in Basic mode."
            )
        else:
            notes.append(
                "Alpaca historical news feed was queried successfully with strict point-in-time filtering."
                if news_available
                else "Historical news feed was not verified for this session; catalyst/news signals stayed fail-closed."
            )
            if not sec_available:
                notes.append(
                    "Exact point-in-time SEC evidence was unavailable for this session; same-day date-only filing records were not used."
                )
            if not macro_available:
                notes.append(
                    "Point-in-time macro/FRED vintage was unavailable for this session and did not influence decisions."
                )
        return DataQualityReport(
            real_historical_data=real_historical,
            missing_option_chains=missing_option_chains,
            unavailable_news=0 if news_available else 1,
            unavailable_sec_filings=0 if sec_available else 1,
            unavailable_macro=0 if macro_available else 1,
            stale_records=stale_records,
            substitutions_modeling=substitutions,
            future_leakage_events=leakage_events,
            invalid=invalid,
            notes=notes,
        )

''',
        "truthful data quality audit",
    )
    text = replace_once(
        text,
        "            day_quality = self.data_quality.audit_day(provider, journal) if provider else DataQualityReport(missing_bars=1, invalid=True)\n",
        "            evidence_engine = (\n                getattr(trader.scanner, \"evidence_engine\", None)\n                if trader.scanner is not None\n                else None\n            )\n            day_quality = (\n                self.data_quality.audit_day(\n                    provider, journal, evidence_engine=evidence_engine\n                )\n                if provider\n                else DataQualityReport(missing_bars=1, invalid=True)\n            )\n",
        "pass evidence status to audit",
    )
    path.write_text(text)


patch_replay()
patch_evidence()
patch_validation()
