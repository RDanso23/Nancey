from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def replace(path: str, old: str, new: str, *, count: int = 1) -> None:
    target = ROOT / path
    text = target.read_text()
    found = text.count(old)
    if found < count:
        raise RuntimeError(f"Expected at least {count} match(es) in {path}, found {found}: {old[:140]!r}")
    target.write_text(text.replace(old, new, count))


# ---------------------------------------------------------------------------
# 1) Correctly aggregate visible minute bars into genuine intraday OHLC bars.
# ---------------------------------------------------------------------------
bar_utils = ROOT / "backend/app/domain/bar_utils.py"
bar_utils.write_text('''from app.domain.schemas import Bar\n\n\ndef resample_bars(bars: list[Bar], minutes: int) -> list[Bar]:\n    """Aggregate chronological bars without introducing any future information.\n\n    Buckets are anchored to the first visible bar (normally the regular-session open),\n    so a 60-minute replay bar represents 09:30-10:29 rather than an arbitrary wall-clock hour.\n    The aggregate timestamp is the timestamp of the last source bar currently visible.\n    """\n    if minutes <= 1 or len(bars) <= 1:\n        return list(bars)\n    ordered = sorted(bars, key=lambda item: item.timestamp)\n    anchor = ordered[0].timestamp\n    buckets: dict[int, list[Bar]] = {}\n    for bar in ordered:\n        bucket = int((bar.timestamp - anchor).total_seconds() // (minutes * 60))\n        buckets.setdefault(bucket, []).append(bar)\n    aggregated: list[Bar] = []\n    for bucket in sorted(buckets):\n        items = buckets[bucket]\n        aggregated.append(\n            Bar(\n                symbol=items[0].symbol,\n                timestamp=items[-1].timestamp,\n                open=items[0].open,\n                high=max(item.high for item in items),\n                low=min(item.low for item in items),\n                close=items[-1].close,\n                volume=sum(item.volume for item in items),\n            )\n        )\n    return aggregated\n''')

# ---------------------------------------------------------------------------
# 2) Collapse correlated momentum/trend/relative-strength scoring into one cap.
# ---------------------------------------------------------------------------
replace(
    "backend/app/domain/composite.py",
    "DEFAULT_FRESHNESS_THRESHOLDS = {\n",
    "DIRECTIONAL_TREND_CLUSTER_CAP = 18.0\n\n\nDEFAULT_FRESHNESS_THRESHOLDS = {\n",
)
old_scoring = '''        family_raw: dict[str, float] = defaultdict(float)\n        for signal in confirming:\n            family_raw[signal.family.value] += signal.score * 0.1\n        family_contributions = {\n            family: round(min(raw, self.family_caps.get(family, raw)), 2)\n            for family, raw in family_raw.items()\n        }\n        for signal in confirming:\n            family_total = max(family_raw.get(signal.family.value, 0.0), 1.0)\n            family_cap = self.family_caps.get(signal.family.value, 10.0)\n            signal.family_cap = family_cap\n            signal.capped_contribution = round(\n                min(family_raw[signal.family.value], family_cap) * ((signal.score * 0.1) / family_total),\n                2,\n            )\n'''
new_scoring = '''        cluster_raw: dict[str, float] = defaultdict(float)\n        cluster_caps: dict[str, float] = {}\n        for signal in confirming:\n            cluster = confirmation_cluster(signal.family)\n            cluster_raw[cluster] += signal.score * 0.1\n            if cluster == "directional_trend":\n                cluster_caps[cluster] = DIRECTIONAL_TREND_CLUSTER_CAP\n            else:\n                cluster_caps[cluster] = max(\n                    cluster_caps.get(cluster, 0.0),\n                    self.family_caps.get(signal.family.value, 10.0),\n                )\n        family_contributions = {\n            cluster: round(min(raw, cluster_caps.get(cluster, raw)), 2)\n            for cluster, raw in cluster_raw.items()\n        }\n        for signal in confirming:\n            cluster = confirmation_cluster(signal.family)\n            cluster_total = max(cluster_raw.get(cluster, 0.0), 1.0)\n            cluster_cap = cluster_caps.get(cluster, 10.0)\n            signal.family_cap = cluster_cap\n            signal.capped_contribution = round(\n                min(cluster_raw[cluster], cluster_cap) * ((signal.score * 0.1) / cluster_total),\n                2,\n            )\n'''
replace("backend/app/domain/composite.py", old_scoring, new_scoring)
replace(
    "backend/app/domain/composite.py",
    '''        component_values = [\n            ScoreComponent(name="trend", raw=trend_score, contribution=round(trend_score * 0.18, 2)),\n            ScoreComponent(name="chart", raw=chart_score, contribution=round(chart_score * 0.16, 2)),\n''',
    '''        directional_quality_score = round(trend_score * 0.8 + relative_strength_score * 0.2)\n        component_values = [\n            ScoreComponent(\n                name="directional_quality",\n                raw=directional_quality_score,\n                contribution=round(directional_quality_score * 0.18, 2),\n                note="Trend and relative strength share one directional-quality component to avoid double counting.",\n            ),\n            ScoreComponent(name="chart", raw=chart_score, contribution=round(chart_score * 0.16, 2)),\n''',
)
replace(
    "backend/app/domain/composite.py",
    '''            ScoreComponent(\n                name="relative_strength",\n                raw=relative_strength_score,\n                contribution=round(relative_strength_score * 0.05, 2),\n            ),\n''',
    "",
)
replace(
    "backend/app/domain/composite.py",
    '''        for family, contribution in family_contributions.items():\n            component_values.append(\n                ScoreComponent(\n                    name=f"family:{family}",\n                    raw=family_raw[family],\n                    cap=self.family_caps.get(family),\n                    contribution=contribution,\n                    note="Capped so correlated strategies cannot stack unlimited confidence.",\n                )\n            )\n''',
    '''        for cluster, contribution in family_contributions.items():\n            component_values.append(\n                ScoreComponent(\n                    name=f"cluster:{cluster}",\n                    raw=cluster_raw[cluster],\n                    cap=cluster_caps.get(cluster),\n                    contribution=contribution,\n                    note="Confirmation contribution is capped by independent evidence cluster.",\n                )\n            )\n''',
)
replace(
    "backend/app/domain/composite.py",
    '            trend_score_daily=timeframe_scores.get("daily", trend_score),\n            trend_score_weekly=timeframe_scores.get("weekly", trend_score),\n',
    '            trend_score_daily=timeframe_scores.get("daily", 50),\n            trend_score_weekly=timeframe_scores.get("weekly", 50),\n',
)

# ---------------------------------------------------------------------------
# 3) Scanner uses true resampled intraday bars; no fake daily/weekly timeframes.
#    Relative volume becomes actual latest-minute expansion vs recent minute bars.
# ---------------------------------------------------------------------------
replace(
    "backend/app/services/scanner.py",
    "from app.domain.chart import ChartIntelligenceEngine\n",
    "from app.domain.bar_utils import resample_bars\nfrom app.domain.chart import ChartIntelligenceEngine\n",
)
replace(
    "backend/app/services/scanner.py",
    "from app.services.market_clock import MarketClock\n",
    "from app.services.market_clock import MarketClock\n\n\ndef _apply_real_minute_volume_context(quote, bars):\n"
    "    if len(bars) < 2:\n"
    "        return\n"
    "    previous = bars[-21:-1]\n"
    "    if not previous:\n"
    "        return\n"
    "    average = sum(bar.volume for bar in previous) / len(previous)\n"
    "    if average <= 0:\n"
    "        return\n"
    "    quote.volume = max(1, int(bars[-1].volume))\n"
    "    quote.avg_volume = max(1, int(average))\n",
)
old_frames = '''            bars = await self.market_data.get_bars(symbol, limit=60)\n            bars_by_timeframe = {\n                "1m": bars[-30:],\n                "5m": bars[-45::5] or bars,\n                "15m": bars[-60::15] or bars,\n                "1h": bars[-60::30] or bars,\n                "daily": bars,\n                "weekly": bars,\n            }\n            trend = self.trend_engine.score(symbol, bars_by_timeframe)\n            chart = self.chart_engine.analyze(symbol, bars)\n'''
new_frames = '''            bars = await self.market_data.get_bars(symbol, timeframe="1Min", limit=180)\n            if len(bars) < 3:\n                continue\n            _apply_real_minute_volume_context(quote, bars)\n            bars_by_timeframe = {\n                "1m": bars[-30:],\n                "5m": resample_bars(bars, 5)[-18:],\n                "15m": resample_bars(bars, 15)[-12:],\n                "1h": resample_bars(bars, 60)[-6:],\n            }\n            bars_by_timeframe = {name: frame for name, frame in bars_by_timeframe.items() if len(frame) >= 3}\n            trend = self.trend_engine.score(symbol, bars_by_timeframe)\n            chart = self.chart_engine.analyze(symbol, bars[-60:])\n'''
replace("backend/app/services/scanner.py", old_frames, new_frames)
replace(
    "backend/app/services/scanner.py",
    '                source="market_data:alpaca_or_demo",\n',
    '                source=getattr(self.market_data, "data_source_label", getattr(self.market_data, "historical_data_source", "market_data:unknown")),\n',
)

# Replay get_bars now honors intraday timeframe requests using only visible source bars.
replace(
    "backend/app/adapters/market_data/replay.py",
    "from app.config import Settings\n",
    "from app.config import Settings\nfrom app.domain.bar_utils import resample_bars\n",
)
replace(
    "backend/app/adapters/market_data/replay.py",
    '''    async def get_bars(self, symbol: str, timeframe: str = "1Min", limit: int = 60) -> list[Bar]:\n        del timeframe\n        await self.initialize()\n        visible = self._visible_bars(symbol)\n        return visible[-limit:]\n''',
    '''    async def get_bars(self, symbol: str, timeframe: str = "1Min", limit: int = 60) -> list[Bar]:\n        await self.initialize()\n        visible = self._visible_bars(symbol)\n        normalized = timeframe.lower().replace(" ", "")\n        if normalized in {"1min", "1t", "1m"}:\n            return visible[-limit:]\n        minutes = {\n            "5min": 5,\n            "5t": 5,\n            "15min": 15,\n            "15t": 15,\n            "1hour": 60,\n            "1h": 60,\n        }.get(normalized)\n        if minutes is None:\n            return []\n        return resample_bars(visible, minutes)[-limit:]\n''',
)

# ---------------------------------------------------------------------------
# 4) Normal Alpaca market data: real source timestamps and real volume fields.
#    A short cache protects the Basic 200 requests/min limit during 5-second loops.
# ---------------------------------------------------------------------------
replace(
    "backend/app/config.py",
    '    nancy_market_data_mode: Literal["basic", "full_market"] = "basic"\n',
    '    nancy_market_data_mode: Literal["basic", "full_market"] = "basic"\n'
    '    nancy_market_data_alpaca_feed: Literal["iex", "sip", "delayed_sip"] = "iex"\n'
    '    nancy_market_data_cache_seconds: float = 10.0\n',
)
replace(
    "backend/app/adapters/market_data/alpaca.py",
    "class AlpacaBasicProvider(MarketDataProvider):\n    def __init__(self, settings: Settings):\n        self.settings = settings\n",
    "class AlpacaBasicProvider(MarketDataProvider):\n"
    "    def __init__(self, settings: Settings):\n"
    "        self.settings = settings\n"
    "        self.feed = settings.nancy_market_data_alpaca_feed\n"
    "        self.data_source_label = f\"alpaca_{self.feed}_real\" if settings.is_paper_configured else \"deterministic_demo\"\n"
    "        self._quote_cache: dict[str, tuple[datetime, Quote]] = {}\n"
    "        self._bars_cache: dict[tuple[str, str, int], tuple[datetime, list[Bar]]] = {}\n",
)
replace(
    "backend/app/adapters/market_data/alpaca.py",
    '''    async def capability(self) -> DataCapability:\n        return DataCapability(\n            mode=MarketDataMode.BASIC,\n            full_consolidated_equities=False,\n            real_time_options=False,\n            full_market_scanner=False,\n            status_label="Active",\n            message="Basic data mode active. Whole-market and real-time options visibility are limited.",\n        )\n''',
    '''    async def capability(self) -> DataCapability:\n        real = self._headers() is not None\n        return DataCapability(\n            mode=MarketDataMode.BASIC,\n            full_consolidated_equities=real and self.feed == "sip",\n            real_time_options=False,\n            full_market_scanner=False,\n            status_label="Real Alpaca" if real else "Demo",\n            message=(\n                f"Real Alpaca {self.feed.upper()} stock data active."\n                if real\n                else "Deterministic demo market data active; not valid for profitability claims."\n            ),\n        )\n''',
)
start = (ROOT / "backend/app/adapters/market_data/alpaca.py").read_text()
old_quote_start = start.index("    async def get_quote(self, symbol: str) -> Quote:\n")
old_quote_end = start.index("\n    async def get_bars", old_quote_start)
new_quote = '''    def _cache_fresh(self, fetched_at: datetime) -> bool:\n        return (datetime.now(tz=UTC) - fetched_at).total_seconds() < self.settings.nancy_market_data_cache_seconds\n\n    @staticmethod\n    def _timestamp(value: object) -> datetime:\n        timestamp = datetime.fromisoformat(str(value))\n        return timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=UTC)\n\n    async def get_quote(self, symbol: str) -> Quote:\n        cached = self._quote_cache.get(symbol)\n        if cached and self._cache_fresh(cached[0]):\n            return cached[1].model_copy(deep=True)\n        headers = self._headers()\n        if headers:\n            try:\n                async with httpx.AsyncClient(base_url=self.settings.alpaca_market_data_base_url, timeout=8) as client:\n                    response = await client.get(\n                        f"/v2/stocks/{symbol}/snapshot",\n                        params={"feed": self.feed},\n                        headers=headers,\n                    )\n                    response.raise_for_status()\n                    payload = response.json()\n                latest_quote = payload.get("latestQuote") or {}\n                latest_trade = payload.get("latestTrade") or {}\n                daily_bar = payload.get("dailyBar") or {}\n                previous_bar = payload.get("prevDailyBar") or {}\n                minute_bar = payload.get("minuteBar") or {}\n                bid = float(latest_quote.get("bp") or 0)\n                ask = float(latest_quote.get("ap") or 0)\n                last = float(latest_trade.get("p") or minute_bar.get("c") or ((bid + ask) / 2 if bid and ask else 0))\n                source_timestamp = latest_quote.get("t") or latest_trade.get("t") or minute_bar.get("t")\n                volume = int(daily_bar.get("v") or minute_bar.get("v") or 0)\n                prior_volume = int(previous_bar.get("v") or volume or 1)\n                if bid > 0 and ask > 0 and last > 0 and source_timestamp:\n                    quote = Quote(\n                        symbol=symbol,\n                        bid=bid,\n                        ask=ask,\n                        last=last,\n                        volume=max(1, volume),\n                        avg_volume=max(1, prior_volume),\n                        timestamp=self._timestamp(source_timestamp),\n                    )\n                    self._quote_cache[symbol] = (datetime.now(tz=UTC), quote)\n                    return quote.model_copy(deep=True)\n            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:\n                raise RuntimeError(\n                    f"Alpaca real snapshot request failed for {symbol}; demo fallback is disabled when credentials are configured."\n                ) from exc\n            raise RuntimeError(\n                f"Alpaca real snapshot for {symbol} did not contain a usable quote/trade timestamp; demo fallback is disabled."\n            )\n        return self._demo_quote(symbol)\n'''
path = ROOT / "backend/app/adapters/market_data/alpaca.py"
text = path.read_text()
text = text[:old_quote_start] + new_quote + text[old_quote_end:]
path.write_text(text)

# Add caching + configurable feed to bars without changing fail-closed semantics.
replace(
    "backend/app/adapters/market_data/alpaca.py",
    '''    async def get_bars(self, symbol: str, timeframe: str = "1Min", limit: int = 60) -> list[Bar]:\n        headers = self._headers()\n        if headers:\n''',
    '''    async def get_bars(self, symbol: str, timeframe: str = "1Min", limit: int = 60) -> list[Bar]:\n        cache_key = (symbol, timeframe, limit)\n        cached = self._bars_cache.get(cache_key)\n        if cached and self._cache_fresh(cached[0]):\n            return list(cached[1])\n        headers = self._headers()\n        if headers:\n''',
)
replace(
    "backend/app/adapters/market_data/alpaca.py",
    '                        params={"timeframe": timeframe, "limit": limit, "feed": "iex"},\n',
    '                        params={"timeframe": timeframe, "limit": limit, "feed": self.feed},\n',
)
replace(
    "backend/app/adapters/market_data/alpaca.py",
    '''                    if payload:\n                        return [\n                            Bar(\n                                symbol=symbol,\n                                timestamp=datetime.fromisoformat(item["t"]),\n                                open=float(item["o"]),\n                                high=float(item["h"]),\n                                low=float(item["l"]),\n                                close=float(item["c"]),\n                                volume=int(item["v"]),\n                            )\n                            for item in payload\n                        ]\n''',
    '''                    if payload:\n                        bars = [\n                            Bar(\n                                symbol=symbol,\n                                timestamp=self._timestamp(item["t"]),\n                                open=float(item["o"]),\n                                high=float(item["h"]),\n                                low=float(item["l"]),\n                                close=float(item["c"]),\n                                volume=int(item["v"]),\n                            )\n                            for item in payload\n                        ]\n                        self._bars_cache[cache_key] = (datetime.now(tz=UTC), bars)\n                        return list(bars)\n''',
)

# Full-market entitlement test must explicitly request SIP/OPRA, not accidentally test IEX defaults.
replace(
    "backend/app/adapters/market_data/alpaca.py",
    '                equities = await client.get("/v2/stocks/SPY/quotes/latest", headers=headers)\n                options = await client.get("/v1beta1/options/snapshots/SPY", headers=headers)\n',
    '                equities = await client.get("/v2/stocks/SPY/quotes/latest", params={"feed": "sip"}, headers=headers)\n                options = await client.get("/v1beta1/options/snapshots/SPY", params={"feed": "opra"}, headers=headers)\n',
)

# ---------------------------------------------------------------------------
# 5) Harden the Alpaca broker adapter before any future real-paper activation.
# ---------------------------------------------------------------------------
broker = ROOT / "backend/app/adapters/broker/alpaca.py"
broker.write_text('''from collections.abc import AsyncIterator\nfrom datetime import datetime\n\nimport httpx\n\nfrom app.adapters.broker.base import BrokerAdapter\nfrom app.config import Settings\nfrom app.domain.enums import OrderSide, OrderStatus, OrderType, TradingMode\nfrom app.domain.schemas import AccountSnapshot, Order, Position\n\n\nALPACA_STATUS_MAP = {\n    "new": OrderStatus.ACCEPTED,\n    "accepted": OrderStatus.ACCEPTED,\n    "pending_new": OrderStatus.SUBMITTED,\n    "accepted_for_bidding": OrderStatus.ACCEPTED,\n    "partially_filled": OrderStatus.PARTIALLY_FILLED,\n    "filled": OrderStatus.FILLED,\n    "pending_cancel": OrderStatus.SUBMITTED,\n    "pending_replace": OrderStatus.SUBMITTED,\n    "done_for_day": OrderStatus.CANCELED,\n    "canceled": OrderStatus.CANCELED,\n    "expired": OrderStatus.EXPIRED,\n    "replaced": OrderStatus.CANCELED,\n    "stopped": OrderStatus.ACCEPTED,\n    "rejected": OrderStatus.REJECTED,\n    "suspended": OrderStatus.REJECTED,\n    "calculated": OrderStatus.FILLED,\n}\n\n\nORDER_TYPE_TO_ALPACA = {\n    OrderType.MARKET: "market",\n    OrderType.LIMIT: "limit",\n    OrderType.MARKETABLE_LIMIT: "limit",\n    OrderType.STOP: "stop",\n    OrderType.STOP_LIMIT: "stop_limit",\n}\n\n\nclass AlpacaBroker(BrokerAdapter):\n    """Trading-API broker adapter. Not selected by NancyRuntime until async fill/restart integration is complete."""\n\n    def __init__(self, settings: Settings, live: bool = False):\n        self.settings = settings\n        self.live = live\n        self.base_url = settings.alpaca_live_base_url if live else settings.alpaca_paper_base_url\n        self.api_key = settings.alpaca_live_api_key if live else settings.alpaca_paper_api_key\n        self.secret_key = settings.alpaca_live_secret_key if live else settings.alpaca_paper_secret_key\n\n    def _headers(self) -> dict[str, str]:\n        if not self.api_key or not self.secret_key:\n            raise RuntimeError("Alpaca credentials are not configured")\n        return {\n            "APCA-API-KEY-ID": self.api_key.get_secret_value(),\n            "APCA-API-SECRET-KEY": self.secret_key.get_secret_value(),\n        }\n\n    @staticmethod\n    def _dt(value):\n        return datetime.fromisoformat(value) if value else None\n\n    @staticmethod\n    def _status(value: str | None) -> OrderStatus:\n        return ALPACA_STATUS_MAP.get(value or "", OrderStatus.SUBMITTED)\n\n    def _order_from_payload(self, item: dict, fallback: Order | None = None) -> Order:\n        order = fallback or Order(\n            symbol=item.get("symbol", ""),\n            side=OrderSide(item.get("side", "buy")),\n            qty=float(item.get("qty") or 0),\n        )\n        order.id = item.get("id", order.id)\n        order.client_order_id = item.get("client_order_id") or order.client_order_id\n        order.status = self._status(item.get("status"))\n        order.filled_qty = float(item.get("filled_qty") or 0)\n        order.remaining_qty = max(0.0, order.qty - order.filled_qty)\n        order.filled_avg_price = float(item["filled_avg_price"]) if item.get("filled_avg_price") else None\n        order.limit_price = float(item["limit_price"]) if item.get("limit_price") else order.limit_price\n        order.stop_price = float(item["stop_price"]) if item.get("stop_price") else order.stop_price\n        order.submitted_at = self._dt(item.get("submitted_at"))\n        order.filled_at = self._dt(item.get("filled_at"))\n        if order.status == OrderStatus.REJECTED:\n            order.rejection_reason = item.get("reject_reason") or item.get("message") or "Alpaca rejected order"\n        return order\n\n    async def get_account(self) -> AccountSnapshot:\n        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:\n            response = await client.get("/v2/account", headers=self._headers())\n            response.raise_for_status()\n            payload = response.json()\n        return AccountSnapshot(\n            account_id=payload.get("id", "alpaca"),\n            mode=TradingMode.LIVE if self.live else TradingMode.PAPER,\n            equity=float(payload.get("equity", 0)),\n            buying_power=float(payload.get("buying_power", 0)),\n            cash=float(payload.get("cash", 0)),\n            pattern_day_trader=bool(payload.get("pattern_day_trader", False)),\n            margin_enabled=payload.get("account_type") == "margin",\n        )\n\n    async def get_positions(self) -> list[Position]:\n        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:\n            response = await client.get("/v2/positions", headers=self._headers())\n            response.raise_for_status()\n            payload = response.json()\n        return [\n            Position(\n                symbol=item["symbol"],\n                qty=float(item["qty"]),\n                avg_entry_price=float(item["avg_entry_price"]),\n                market_price=float(item.get("current_price") or item["avg_entry_price"]),\n                unrealized_pnl=float(item.get("unrealized_pl", 0)),\n            )\n            for item in payload\n        ]\n\n    async def get_orders(self) -> list[Order]:\n        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:\n            response = await client.get("/v2/orders", params={"status": "all", "limit": 100}, headers=self._headers())\n            response.raise_for_status()\n            payload = response.json()\n        return [self._order_from_payload(item) for item in payload]\n\n    async def get_buying_power(self) -> float:\n        return (await self.get_account()).buying_power\n\n    async def get_market_clock(self) -> dict[str, object]:\n        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:\n            response = await client.get("/v2/clock", headers=self._headers())\n            response.raise_for_status()\n            return response.json()\n\n    async def submit_order(self, order: Order) -> Order:\n        alpaca_type = ORDER_TYPE_TO_ALPACA.get(order.order_type)\n        if alpaca_type is None:\n            raise ValueError(f"Unsupported Alpaca equity order type: {order.order_type}")\n        payload = {\n            "symbol": order.symbol,\n            "qty": str(order.qty),\n            "side": order.side.value,\n            "type": alpaca_type,\n            "time_in_force": "day",\n            "client_order_id": order.client_order_id,\n        }\n        if alpaca_type in {"limit", "stop_limit"}:\n            if order.limit_price is None:\n                raise ValueError("Alpaca limit/stop-limit orders require limit_price")\n            payload["limit_price"] = str(order.limit_price)\n        if alpaca_type in {"stop", "stop_limit"}:\n            if order.stop_price is None:\n                raise ValueError("Alpaca stop/stop-limit orders require stop_price")\n            payload["stop_price"] = str(order.stop_price)\n        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:\n            response = await client.post("/v2/orders", json=payload, headers=self._headers())\n            response.raise_for_status()\n            item = response.json()\n        return self._order_from_payload(item, order)\n\n    async def replace_order(self, order_id: str, order: Order) -> Order:\n        payload: dict[str, str] = {"qty": str(order.qty)}\n        if order.limit_price is not None:\n            payload["limit_price"] = str(order.limit_price)\n        if order.stop_price is not None:\n            payload["stop_price"] = str(order.stop_price)\n        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:\n            response = await client.patch(f"/v2/orders/{order_id}", json=payload, headers=self._headers())\n            response.raise_for_status()\n            return self._order_from_payload(response.json(), order)\n\n    async def cancel_order(self, order_id: str) -> None:\n        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:\n            response = await client.delete(f"/v2/orders/{order_id}", headers=self._headers())\n            response.raise_for_status()\n\n    async def cancel_all_orders(self) -> None:\n        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:\n            response = await client.delete("/v2/orders", headers=self._headers())\n            response.raise_for_status()\n\n    async def close_position(self, symbol: str) -> Order | None:\n        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:\n            response = await client.delete(f"/v2/positions/{symbol}", headers=self._headers())\n            response.raise_for_status()\n            item = response.json()\n        return self._order_from_payload(item)\n\n    async def close_all_positions(self) -> list[Order]:\n        async with httpx.AsyncClient(base_url=self.base_url, timeout=10) as client:\n            response = await client.delete("/v2/positions", headers=self._headers())\n            response.raise_for_status()\n            payload = response.json()\n        orders: list[Order] = []\n        for item in payload:\n            body = item.get("body") if isinstance(item, dict) else None\n            if isinstance(body, dict):\n                orders.append(self._order_from_payload(body))\n        return orders\n\n    async def stream_trade_updates(self) -> AsyncIterator[dict[str, object]]:\n        if False:\n            yield {}\n''')

# ---------------------------------------------------------------------------
# 6) Research workflow uses historical SIP; docs say old historical requests can
#    query SIP without a real-time SIP subscription. Fail closed if account forbids it.
# ---------------------------------------------------------------------------
replace(
    ".github/workflows/real-historical-replay.yml",
    "      NANCY_REPLAY_ALPACA_FEED: iex\n",
    "      NANCY_REPLAY_ALPACA_FEED: sip\n",
)

# Environment examples for the normal data cache/feed.
env = ROOT / ".env.example"
env_text = env.read_text()
if "NANCY_MARKET_DATA_ALPACA_FEED=" not in env_text:
    env_text += "\nNANCY_MARKET_DATA_ALPACA_FEED=iex\nNANCY_MARKET_DATA_CACHE_SECONDS=10\n"
env.write_text(env_text)

# Record what is and is not being claimed.
doc = ROOT / "docs/research-hardening-2026-08.md"
doc.write_text(doc.read_text() + '''\n## Market-data integrity pass\n\n- Momentum, trend and relative-strength no longer stack separate family-score caps; they share one directional-trend cluster cap and one directional-quality component.\n- Intraday 5m/15m/1h trend bars are real OHLC aggregates of only the visible 1-minute bars. Same-session minute history is no longer labeled as daily or weekly data.\n- Strategy relative-volume input is the latest real minute volume versus recent real minute volume, not a fabricated constant.\n- Normal Alpaca quote timestamps come from Alpaca source data, and snapshot daily/previous-day volume replaces placeholder quote volume.\n- The research workflow requests historical SIP, which is consolidated across US exchanges; it fails closed if Alpaca denies the request.\n- Historical bid/ask replay remains modeled until an efficient point-in-time historical-quote cache is implemented.\n- The Alpaca Trading-API broker adapter now understands Alpaca order states and stop/stop-limit fields, but NancyRuntime still intentionally uses the local simulated PaperBroker until asynchronous fill and restart reconciliation are completed end-to-end.\n''')

# ---------------------------------------------------------------------------
# Tests: resampling/no-lookahead structure, correlated score cap, real snapshot
# source timestamp/volume, and broker status/order mapping.
# ---------------------------------------------------------------------------
test = ROOT / "tests/backend/test_data_integrity_hardening.py"
test.write_text('''from datetime import UTC, datetime, timedelta\n\nimport httpx\nimport pytest\nfrom pydantic import SecretStr\n\nfrom app.adapters.broker.alpaca import AlpacaBroker\nfrom app.adapters.market_data.alpaca import AlpacaBasicProvider\nfrom app.domain.bar_utils import resample_bars\nfrom app.domain.composite import CompositeOpportunityEngine\nfrom app.domain.enums import InformationStatus, OrderSide, OrderStatus, OrderType, SignalDirection\nfrom app.domain.schemas import Bar, InformationProvenance, Opportunity, Order, Quote\nfrom app.config import Settings\n\n\ndef make_bars(count=10):\n    start = datetime(2026, 1, 2, 14, 30, tzinfo=UTC)\n    return [\n        Bar(symbol="SPY", timestamp=start + timedelta(minutes=i), open=100+i, high=101+i, low=99+i, close=100.5+i, volume=100+i)\n        for i in range(count)\n    ]\n\n\ndef raw(strategy: str) -> Opportunity:\n    return Opportunity(\n        symbol="MSFT",\n        direction=SignalDirection.LONG,\n        score=90,\n        trend_score=90,\n        chart_score=80,\n        catalyst_score=0,\n        execution_score=90,\n        risk_meter=10,\n        strategy=strategy,\n        thesis=strategy,\n        quote=Quote(symbol="MSFT", bid=100, ask=100.1, last=100.05, volume=200, avg_volume=100),\n        provenance=InformationProvenance(source="test", public_status=InformationStatus.PUBLIC, reliability=0.9),\n    )\n\n\ndef test_resample_bars_uses_real_ohlcv_and_visible_last_timestamp():\n    source = make_bars(10)\n    five = resample_bars(source, 5)\n    assert len(five) == 2\n    assert five[0].open == source[0].open\n    assert five[0].close == source[4].close\n    assert five[0].high == max(item.high for item in source[:5])\n    assert five[0].low == min(item.low for item in source[:5])\n    assert five[0].volume == sum(item.volume for item in source[:5])\n    assert five[0].timestamp == source[4].timestamp\n\n\ndef test_directional_cluster_score_is_capped_once():\n    engine = CompositeOpportunityEngine()\n    composite = engine.aggregate([raw("momentum"), raw("trend-following"), raw("relative-strength")])[0][0]\n    contributions = composite.opportunity_score_breakdown.family_contributions\n    assert "directional_trend" in contributions\n    assert contributions["directional_trend"] <= 18.0\n    assert "momentum" not in contributions\n    assert "trend" not in contributions\n    assert "relative_strength" not in contributions\n    names = {component.name for component in composite.opportunity_score_breakdown.components}\n    assert "directional_quality" in names\n    assert "relative_strength" not in names\n\n\n@pytest.mark.asyncio\nasync def test_alpaca_snapshot_uses_source_timestamp_and_real_volume(monkeypatch):\n    source_time = "2026-08-17T13:30:01Z"\n    async def handler(request):\n        return httpx.Response(200, json={\n            "latestQuote": {"bp": 99.9, "ap": 100.1, "t": source_time},\n            "latestTrade": {"p": 100.0, "t": source_time},\n            "minuteBar": {"c": 100.0, "v": 1234, "t": source_time},\n            "dailyBar": {"v": 456789},\n            "prevDailyBar": {"v": 400000},\n        })\n    transport = httpx.MockTransport(handler)\n    original = httpx.AsyncClient\n    class Client(original):\n        def __init__(self, *args, **kwargs):\n            kwargs["transport"] = transport\n            super().__init__(*args, **kwargs)\n    monkeypatch.setattr(httpx, "AsyncClient", Client)\n    settings = Settings(alpaca_paper_api_key=SecretStr("k"), alpaca_paper_secret_key=SecretStr("s"))\n    quote = await AlpacaBasicProvider(settings).get_quote("SPY")\n    assert quote.timestamp == datetime.fromisoformat(source_time)\n    assert quote.volume == 456789\n    assert quote.avg_volume == 400000\n    assert quote.last == 100.0\n\n\ndef test_alpaca_broker_maps_active_and_terminal_statuses():\n    broker = AlpacaBroker(Settings(alpaca_paper_api_key=SecretStr("k"), alpaca_paper_secret_key=SecretStr("s")))\n    assert broker._status("new") == OrderStatus.ACCEPTED\n    assert broker._status("partially_filled") == OrderStatus.PARTIALLY_FILLED\n    assert broker._status("filled") == OrderStatus.FILLED\n    assert broker._status("rejected") == OrderStatus.REJECTED\n\n\n@pytest.mark.asyncio\nasync def test_alpaca_broker_sends_stop_limit_fields(monkeypatch):\n    captured = {}\n    async def handler(request):\n        captured.update(__import__("json").loads(request.content.decode()))\n        return httpx.Response(200, json={\n            "id": "abc", "client_order_id": "cid", "symbol": "SPY", "side": "sell",\n            "qty": "1", "filled_qty": "0", "status": "new",\n            "limit_price": "99", "stop_price": "100",\n        })\n    transport = httpx.MockTransport(handler)\n    original = httpx.AsyncClient\n    class Client(original):\n        def __init__(self, *args, **kwargs):\n            kwargs["transport"] = transport\n            super().__init__(*args, **kwargs)\n    monkeypatch.setattr(httpx, "AsyncClient", Client)\n    broker = AlpacaBroker(Settings(alpaca_paper_api_key=SecretStr("k"), alpaca_paper_secret_key=SecretStr("s")))\n    order = Order(client_order_id="cid", symbol="SPY", side=OrderSide.SELL, qty=1, order_type=OrderType.STOP_LIMIT, limit_price=99, stop_price=100)\n    result = await broker.submit_order(order)\n    assert captured["type"] == "stop_limit"\n    assert captured["limit_price"] == "99.0"\n    assert captured["stop_price"] == "100.0"\n    assert result.status == OrderStatus.ACCEPTED\n''')

# One-time patch machinery removes itself only after changes are staged in the workflow checkout.
Path(__file__).unlink()
workflow = ROOT / ".github/workflows/apply-data-integrity-hardening.yml"
if workflow.exists():
    workflow.unlink()

print("market data integrity hardening applied")
