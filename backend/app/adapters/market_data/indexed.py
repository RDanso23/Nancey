"""Read-only SQLite tape: indexed lookups and cursor streaming, never a month in RAM."""

import sqlite3
from collections.abc import Mapping
from datetime import timedelta

import pandas as pd

from app.adapters.market_data.monthly import HistoricalDataUnavailable, MonthlyTapeProvider
from app.domain.monthly import HistoricalEvent
from app.domain.schemas import Bar
from app.services.market_clock import MarketClock


class EventRows:
    def __init__(self, tape, symbol=None, kind=None):
        self.tape, self.symbol, self.kind = tape, symbol, kind

    def __iter__(self):
        return self.tape.iter_events(self.symbol, self.kind)

    def __bool__(self):
        return next(iter(self), None) is not None


class EventKeys(Mapping):
    def __init__(self, tape):
        self.tape = tape

    def __getitem__(self, key):
        return EventRows(self.tape, *key)

    def __iter__(self):
        db = self.tape.connect()
        try:
            yield from db.execute("SELECT DISTINCT symbol,kind FROM events")
        finally:
            db.close()

    def __len__(self):
        return sum(1 for _ in self)


class IndexedMonthlyTapeProvider(MonthlyTapeProvider):
    def __init__(self, settings, manifest, path, clock):
        self.settings, self.manifest, self.path, self.clock = settings, manifest, path, clock
        self.exchange = MarketClock(settings)
        self._events = EventRows(self)
        self._by_key = EventKeys(self)

    def connect(self):
        db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        db.execute("PRAGMA cache_size=-2048")
        db.execute("PRAGMA query_only=ON")
        return db

    def fork(self, clock):
        return type(self)(self.settings, self.manifest, self.path, clock)

    def kind_events(self, kind):
        return self.iter_events(kind=kind)

    def interval_events(self, symbol, kind, start, end):
        return self.iter_events(symbol, kind, timestamp_start=start, timestamp_end=end)

    def iter_events(self, symbol=None, kind=None, start=None, end=None, timestamp_start=None, timestamp_end=None):
        conditions, args = [], []
        for column, value in (("symbol", symbol), ("kind", kind)):
            if value is not None:
                conditions.append(column + "=?")
                args.append(value)
        if start is not None:
            conditions.append("available_us>?")
            args.append(pd.Timestamp(start).value // 1000)
        if end is not None:
            conditions.append("available_us<=?")
            args.append(pd.Timestamp(end).value // 1000)
        if timestamp_start is not None:
            conditions.append("timestamp_ns>=?")
            args.append(pd.Timestamp(timestamp_start).value)
        if timestamp_end is not None:
            conditions.append("timestamp_ns<?")
            args.append(pd.Timestamp(timestamp_end).value)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        # Connections close even when a consumer stops early.
        db = self.connect()
        try:
            for row in db.execute("SELECT event FROM events" + where + " ORDER BY available_us,timestamp_ns,symbol,kind,id", args):
                yield HistoricalEvent.model_validate_json(row[0])
        finally:
            db.close()

    def visible(self, symbol, kind):
        return self.iter_events(symbol, kind, end=self.clock)

    def latest(self, symbol, kind, eligible=False):
        allowed = {"R", "@"} if kind == "quote" else {"@"}
        db = self.connect()
        try:
            for row in db.execute("SELECT event FROM events WHERE symbol=? AND kind=? AND available_us<=? ORDER BY available_us DESC,timestamp_ns DESC,id DESC", (symbol, kind, pd.Timestamp(self.clock).value // 1000)):
                event = HistoricalEvent.model_validate_json(row[0])
                if not eligible or not set(event.payload.get("conditions", [])) - allowed:
                    return event
        finally:
            db.close()
        return None

    def halted(self, symbol, at=None):
        db = self.connect()
        try:
            row = db.execute("SELECT kind FROM events WHERE symbol=? AND kind IN ('halt','resume') AND available_us<=? ORDER BY available_us DESC,id DESC LIMIT 1", (symbol, pd.Timestamp(at or self.clock).value // 1000)).fetchone()
            return bool(row and row[0] == "halt")
        finally:
            db.close()

    def execution_events(self, start, end, symbol):
        return (e for e in self.iter_events(symbol, start=start, end=end) if e.kind in {"quote", "trade", "halt", "resume"})

    def visible_bars(self, symbol):
        # Compatibility iterator; latest revision replaces its interval in SQL.
        db = self.connect()
        try:
            query = "SELECT event FROM (SELECT event,timestamp_ns,ROW_NUMBER() OVER (PARTITION BY timestamp_ns ORDER BY available_us DESC,id DESC) rank FROM events WHERE symbol=? AND kind='bar' AND available_us<=?) WHERE rank=1 ORDER BY timestamp_ns"
            for row in db.execute(query, (symbol, pd.Timestamp(self.clock).value // 1000)):
                yield HistoricalEvent.model_validate_json(row[0])
        finally:
            db.close()

    async def get_bars(self, symbol, timeframe="1Min", limit=60):
        if timeframe not in {"1Min", "1m"}:
            raise HistoricalDataUnavailable("Unsupported historical timeframe")
        db = self.connect()
        try:
            rows = db.execute("SELECT event FROM (SELECT event,timestamp_ns,ROW_NUMBER() OVER (PARTITION BY timestamp_ns ORDER BY available_us DESC,id DESC) rank FROM events WHERE symbol=? AND kind='bar' AND available_us<=?) WHERE rank=1 ORDER BY timestamp_ns DESC LIMIT ?", (symbol, pd.Timestamp(self.clock).value // 1000, limit)).fetchall()
        finally:
            db.close()
        completed = []
        for row in reversed(rows):
            event = HistoricalEvent.model_validate_json(row[0])
            end = event.timestamp + timedelta(minutes=1)
            if end > event.available_at:
                raise HistoricalDataUnavailable("Full candle before completion")
            completed.append(Bar(symbol=symbol, timestamp=end, **{k: event.payload[k] for k in ("open", "high", "low", "close", "volume")}))
        if not completed:
            raise HistoricalDataUnavailable("No closed historical bars")
        market = self.status()
        if market.regular_open and self.clock >= market.regular_open + timedelta(minutes=1) and (self.clock - completed[-1].timestamp).total_seconds() > self.settings.freshness_thresholds_seconds["bars"]:
            raise HistoricalDataUnavailable("DATA_STALE (bars)")
        return completed
