"""Past-only archival tape. No demo fallback, HTTP or brokerage access."""

import hashlib
import json
from bisect import bisect_right
from datetime import datetime, timedelta
from pathlib import Path

from app.adapters.market_data.base import MarketDataProvider
from app.domain.enums import MarketDataMode
from app.domain.monthly import HistoricalEvent
from app.domain.schemas import Bar, DataCapability, Quote
from app.services.historical_ingestion import digest_file
from app.services.market_clock import EASTERN, MarketClock


class HistoricalDataUnavailable(RuntimeError):
    pass


class MonthlyTapeProvider(MarketDataProvider):
    def __init__(self, settings, manifest: dict, events: list[HistoricalEvent], clock: datetime):
        self.settings = settings
        self.manifest = manifest
        self.clock = clock
        self.exchange = MarketClock(settings)
        self._events = sorted(events, key=lambda e: (e.available_at, e.timestamp, e.symbol, e.kind))
        self._by_key: dict[tuple[str, str], list[HistoricalEvent]] = {}
        for event in self._events:
            self._by_key.setdefault((event.symbol, event.kind), []).append(event)
        self._times = {key: [e.available_at for e in rows] for key, rows in self._by_key.items()}
        self._bar_cache = {}

    @classmethod
    def load(cls, settings, directory: Path, clock: datetime):
        manifest = json.loads((directory / "manifest.json").read_text())
        if manifest.get("usage") == "RESEARCH_ONLY" or manifest.get("format") == "research-features-v1":
            raise ValueError("Research features cannot be loaded as an execution tape")
        if manifest.get("format") == "indexed-events-v1":
            from app.adapters.market_data.indexed import IndexedMonthlyTapeProvider

            if len(manifest.get("files", [])) != 1:
                raise ValueError("Indexed archive requires one immutable database")
            item = manifest["files"][0]
            path = (directory / item["path"]).resolve()
            if not path.is_relative_to(directory.resolve()) or digest_file(path) != item["sha256"]:
                raise ValueError("Historical archive checksum/path mismatch")
            return IndexedMonthlyTapeProvider(settings, manifest, path, clock)
        events = []
        for item in manifest.get("files", []):
            path = (directory / item["path"]).resolve()
            if not path.is_relative_to(directory.resolve()):
                raise ValueError("Archive file escapes configured directory")
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != item["sha256"]:
                raise ValueError("Historical archive checksum mismatch")
            events.extend(HistoricalEvent.model_validate_json(line) for line in raw.splitlines() if line)
        return cls(settings, manifest, events, clock)

    def fork(self, clock):
        return type(self)(self.settings, self.manifest, self._events, clock)

    def kind_events(self, kind):
        return (e for e in self._events if e.kind == kind)

    def has_kind(self, kind):
        return next(self.kind_events(kind), None) is not None

    def interval_events(self, symbol, kind, start, end):
        return (e for e in self._by_key.get((symbol, kind), []) if start <= e.timestamp < end)

    def current_time(self):
        return self.clock

    def status(self):
        status = self.exchange.status(self.clock)
        if status.session.value != "regular":
            status.orders_allowed = False
        return status

    def set_clock(self, value):
        if value < self.clock:
            raise ValueError("Historical clock cannot go backwards")
        self.clock = value

    def visible(self, symbol, kind):
        key = (symbol, kind)
        rows = self._by_key.get(key, [])
        return rows[:bisect_right(self._times.get(key, []), self.clock)]

    def latest(self, symbol, kind, eligible=False):
        key = (symbol, kind)
        rows = self._by_key.get(key, [])
        index = bisect_right(self._times.get(key, []), self.clock) - 1
        allowed = {"R", "@"} if kind == "quote" else {"@"}
        while index >= 0:
            event = rows[index]
            if not eligible or not set(event.payload.get("conditions", [])) - allowed:
                return event
            index -= 1
        return None

    def halted(self, symbol, at=None):
        at = at or self.clock
        rows = [e for kind in ("halt", "resume") for e in self._by_key.get((symbol, kind), []) if e.available_at <= at]
        return bool(rows and max(rows, key=lambda e: e.available_at).kind == "halt")

    def visible_bars(self, symbol):
        # Later revisions replace, rather than duplicate, an already completed interval.
        index = bisect_right(self._times.get((symbol, "bar"), []), self.clock)
        cached = self._bar_cache.get(symbol)
        if cached and cached[0] == index:
            return cached[1]
        intervals = {e.timestamp: e for e in self.visible(symbol, "bar")}
        rows = [intervals[t] for t in sorted(intervals)]
        self._bar_cache[symbol] = (index, rows)
        return rows

    async def capability(self):
        return DataCapability(mode=MarketDataMode.BASIC, full_consolidated_equities=self.manifest.get("feed") == "sip", status_label="Historical event archive", message="MONTHLY HISTORICAL ONLY; no synthetic feeds", checked_at=self.clock)

    async def entitlement_test(self):
        return await self.capability()

    async def list_tradable_symbols(self):
        today = self.clock.astimezone(EASTERN).date().isoformat()
        row = self.manifest.get("universe", {}).get(today)
        if not row or datetime.fromisoformat(row["available_at"]) > self.clock:
            raise HistoricalDataUnavailable("Missing past-only historical universe snapshot")
        return list(row["symbols"])

    async def get_quote(self, symbol):
        q, t = self.latest(symbol, "quote", eligible=True), self.latest(symbol, "trade", eligible=True)
        if q is None or t is None or self.halted(symbol):
            raise HistoricalDataUnavailable(f"{symbol}: quote/trade missing or halted")
        for name, event in (("quotes", q), ("trades", t)):
            threshold = self.settings.freshness_thresholds_seconds[name]
            if not 0 <= (self.clock - event.timestamp).total_seconds() <= threshold:
                raise HistoricalDataUnavailable(f"{symbol}: DATA_STALE ({name})")
        bid, ask = float(q.payload["bid"]), float(q.payload["ask"])
        if not 0 < bid <= ask or float(t.payload["price"]) <= 0:
            raise HistoricalDataUnavailable(f"{symbol}: invalid/crossed quote")
        bars = self.visible_bars(symbol)
        today = self.clock.astimezone(EASTERN).date()
        daily_volumes = {}
        for event in bars:
            day = event.timestamp.astimezone(EASTERN).date()
            daily_volumes[day] = daily_volumes.get(day, 0) + int(event.payload["volume"])
        prior = [daily_volumes[d] for d in sorted(daily_volumes) if d < today][-20:]
        if len(prior) < 20:
            raise HistoricalDataUnavailable(f"{symbol}: insufficient real past-only volume warmup")
        if self.manifest.get("real_data"):
            if not all(k in q.payload for k in ("production_daily_volume", "production_previous_daily_volume")):
                raise HistoricalDataUnavailable("As-of production snapshot volume inputs unavailable; closed-bar estimates cannot reproduce current signals")
            volume = int(q.payload["production_daily_volume"])
            average = int(q.payload["production_previous_daily_volume"])
        else:
            # Test fixtures only. Preflight prohibits non-real archives from executing.
            volume, average = daily_volumes.get(today, 0), prior[-1]
        # Preserve today's Basic provider feature semantics, not an improved rvol/last model.
        return Quote(symbol=symbol, bid=bid, ask=ask, last=round((bid + ask) / 2, 4), volume=volume, avg_volume=average, timestamp=q.timestamp, source=self.manifest.get("source", "unknown"))

    async def get_bars(self, symbol, timeframe="1Min", limit=60):
        if timeframe not in {"1Min", "1m"}:
            raise HistoricalDataUnavailable("Frozen scanner uses 1Min bars; unsupported timeframe is not fabricated")
        rows = self.visible_bars(symbol)
        completed = []
        for event in rows:
            end = event.timestamp + timedelta(minutes=1)
            if end > event.available_at:
                raise HistoricalDataUnavailable("Full candle was published before completion")
            completed.append(Bar(symbol=symbol, timestamp=end, **{k: event.payload[k] for k in ("open", "high", "low", "close", "volume")}))
        if not completed:
            raise HistoricalDataUnavailable(f"{symbol}: no closed historical bars")
        market = self.status()
        if market.regular_open and self.clock >= market.regular_open + timedelta(minutes=1) and (self.clock - completed[-1].timestamp).total_seconds() > self.settings.freshness_thresholds_seconds["bars"]:
            raise HistoricalDataUnavailable(f"{symbol}: DATA_STALE (bars)")
        return completed[-limit:]

    def execution_events(self, start, end, symbol):
        selected = []
        for kind in ("quote", "trade", "halt", "resume"):
            key = (symbol, kind)
            times = self._times.get(key, [])
            selected.extend(self._by_key.get(key, [])[bisect_right(times, start):bisect_right(times, end)])
        return sorted(selected, key=lambda e: (e.available_at, e.timestamp, e.symbol, e.kind))
