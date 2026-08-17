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
        '''    async def _news_for_symbol(self, symbol: str, as_of: datetime) -> list[dict]:\n        replay_date = getattr(self.market_data, "replay_date", None)\n        if isinstance(replay_date, date):\n            if replay_date not in self._session_news_cache:\n                async with self._lock:\n                    if replay_date not in self._session_news_cache:\n                        self._session_news_cache[replay_date] = await self._load_replay_day_news(\n                            replay_date\n                        )\n            return [\n                item\n                for item in self._session_news_cache[replay_date]\n                if symbol in {str(value).upper() for value in item.get("symbols", [])}\n                and self._news_timestamp(item) <= as_of\n            ]\n\n        await self.live_news.start([symbol])\n        streamed = self.live_news.items_for(\n            symbol,\n            as_of=as_of,\n            lookback_minutes=self.settings.nancy_replay_news_lookback_minutes,\n        )\n        cached = self._live_news_cache.get(symbol)\n        now = datetime.now(tz=UTC)\n        if cached and (now - cached[0]).total_seconds() < 30:\n            rest_items = [\n                item for item in cached[1] if self._news_timestamp(item) <= as_of\n            ]\n        else:\n            start = as_of - timedelta(\n                minutes=self.settings.nancy_replay_news_lookback_minutes\n            )\n            rest_items = await self._request_news([symbol], start, as_of)\n            self._live_news_cache[symbol] = (now, rest_items)\n        merged: dict[str, dict] = {}\n        for item in [*rest_items, *streamed]:\n            key = str(\n                item.get("id")\n                or f"{self._news_timestamp(item).isoformat()}:{item.get('headline', '')}"\n            )\n            merged[key] = item\n        return sorted(merged.values(), key=self._news_timestamp)\n\n''',
        "live news merge",
    )
    text = replace_between(
        text,
        "    async def _request_news",
        "    def _score_news",
        '''    async def _request_news(\n        self, symbols: list[str], start: datetime, end: datetime\n    ) -> list[dict]:\n        headers = self._alpaca_headers()\n        if not headers:\n            return []\n        params: dict[str, str | int] = {\n            "symbols": ",".join(symbols),\n            "start": start.isoformat(),\n            "end": end.isoformat(),\n            "sort": "asc",\n            "limit": 50,\n            "include_content": "false",\n        }\n        items: list[dict] = []\n        page_token: str | None = None\n        try:\n            async with httpx.AsyncClient(\n                base_url=self.settings.alpaca_market_data_base_url, timeout=15\n            ) as client:\n                for _ in range(20):\n                    request_params = dict(params)\n                    if page_token:\n                        request_params["page_token"] = page_token\n                    response = await alpaca_request_gate.get(\n                        client, "/v1beta1/news", params=request_params, headers=headers\n                    )\n                    response.raise_for_status()\n                    payload = response.json()\n                    page = payload.get("news") or []\n                    if not isinstance(page, list):\n                        raise TypeError("Alpaca news response had an unexpected format")\n                    items.extend(item for item in page if isinstance(item, dict))\n                    page_token = payload.get("next_page_token")\n                    if not page_token:\n                        break\n        except httpx.HTTPError:\n            self.news_feed_failures += 1\n            raise\n        self.news_feed_verified = True\n        return items\n\n''',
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
        "                observations = response.json().get(\"observations\") or []\n",
        "                observations = response.json().get(\"observations\") or []\n                self.macro_feed_verified = True\n",
        "macro feed status",
    )
    text = replace_once(
        text,
        "        self._option_cache[cache_key] = snapshot\n        return snapshot\n",
        "        self.option_research_verified = (\n            self.option_research_verified or snapshot.source.startswith(\"alpaca_\")\n        )\n        self._option_cache[cache_key] = snapshot\n        return snapshot\n",
        "option research status",
    )
    for endpoint in ("/v1beta1/options/snapshots/{symbol}", "/v2/options/contracts", "/v1beta1/options/bars"):
        # Endpoint-specific call replacements are handled below with their exact source text.\n        pass\n    text = replace_once(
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
        '''class DataQualityAuditor:\n    def audit_day(\n        self,\n        provider: HistoricalReplayProvider,\n        journal: list[TradeJournalEntry],\n        leakage_events: int = 0,\n        evidence_engine=None,\n    ) -> DataQualityReport:\n        missing_option_chains = 1 if not provider.options_data_available else 0\n        substitutions = list(provider.limitations)\n        stale_records = sum(\n            1\n            for entry in journal\n            if "DATA_STALE" in {str(code) for code in entry.rejection_reason_codes}\n        )\n        invalid = leakage_events > 0\n        real_historical = provider.historical_data_source != "basic_demo_historical"\n        news_available = bool(\n            real_historical\n            and evidence_engine\n            and getattr(evidence_engine, "news_feed_verified", False)\n        )\n        sec_available = bool(\n            real_historical\n            and evidence_engine\n            and getattr(evidence_engine, "sec_feed_verified", False)\n        )\n        macro_available = bool(\n            real_historical\n            and evidence_engine\n            and getattr(evidence_engine, "macro_feed_verified", False)\n        )\n        option_research_available = bool(\n            real_historical\n            and evidence_engine\n            and getattr(evidence_engine, "option_research_verified", False)\n        )\n        notes: list[str] = []\n        if missing_option_chains:\n            if option_research_available:\n                notes.append(\n                    "Historical option contracts/bars were available for research, but point-in-time historical option BBO execution remains unavailable; option trades are not counted."\n                )\n            else:\n                notes.append(\n                    "Historical executable option-chain/BBO data unavailable; option results are not counted as actual contract trades."\n                )\n        if provider.historical_data_source == "basic_demo_historical":\n            notes.append(\n                "Basic demo historical bars are suitable for pipeline validation, not official profitability claims."\n            )\n            notes.append(\n                "News, SEC filing, and macro replay feeds are not connected in Basic mode."\n            )\n        else:\n            notes.append(\n                "Alpaca historical news feed was queried successfully with strict point-in-time filtering."\n                if news_available\n                else "Historical news feed was not verified for this session; catalyst/news signals stayed fail-closed."\n            )\n            if not sec_available:\n                notes.append(\n                    "Exact point-in-time SEC evidence was unavailable for this session; same-day date-only filing records were not used."\n                )\n            if not macro_available:\n                notes.append(\n                    "Point-in-time macro/FRED vintage was unavailable for this session and did not influence decisions."\n                )\n        return DataQualityReport(\n            real_historical_data=real_historical,\n            missing_option_chains=missing_option_chains,\n            unavailable_news=0 if news_available else 1,\n            unavailable_sec_filings=0 if sec_available else 1,\n            unavailable_macro=0 if macro_available else 1,\n            stale_records=stale_records,\n            substitutions_modeling=substitutions,\n            future_leakage_events=leakage_events,\n            invalid=invalid,\n            notes=notes,\n        )\n\n''',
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
