"""Explicitly approximated research inputs. Never a verified-execution provider."""

import json
import math
import os
import sqlite3
from datetime import timedelta
from heapq import merge
from itertools import pairwise
from pathlib import Path

import pandas as pd
from filelock import FileLock

from app.adapters.market_data.indexed import IndexedMonthlyTapeProvider
from app.adapters.market_data.monthly import HistoricalDataUnavailable
from app.domain.historical_features import RULE_SOURCE, RULE_VERSION, minute_rule
from app.domain.monthly import HistoricalEvent
from app.domain.schemas import Bar, Quote
from app.services.historical_ingestion import atomic_json, digest_file, sync_directory
from app.services.market_clock import EASTERN
from app.services.research_features import ResearchFeatureReader, raw_records


def normalized_research_trade(raw, ns, symbol):
    flags = minute_rule(raw.get("z"), raw.get("c"))
    price, size = raw.get("p"), raw.get("s")
    valid = isinstance(price, (int, float)) and not isinstance(price, bool) and math.isfinite(price) and price > 0
    valid &= isinstance(size, int) and not isinstance(size, bool) and size > 0
    valid &= isinstance(raw.get("x"), str) and isinstance(raw.get("i"), (int, str))
    eligible = flags == (True, True, True) and valid
    return HistoricalEvent(kind="trade", symbol=symbol,
        timestamp=pd.Timestamp((ns + 999) // 1000 * 1000, tz="UTC").to_pydatetime(),
        available_at=pd.Timestamp((ns + 999) // 1000 * 1000, tz="UTC").to_pydatetime(),
        payload={"price": raw.get("p"), "size": raw.get("s"), "raw_conditions": raw.get("c"),
            "raw_tape": raw.get("z"), "raw_exchange": raw.get("x"), "raw_trade_id": raw.get("i"),
            "raw_timestamp_ns": ns, "research_eligible": eligible,
            "conditions": ["@"] if eligible else ["RESEARCH_INELIGIBLE"],
            "normalization_rule": RULE_VERSION, "rule_source": RULE_SOURCE,
            "original_receipt_verified": False})


def research_trade_index(ingestor, query, output):
    report = ingestor.inspect(query)
    if report["status"] != "DOWNLOAD_COMPLETE":
        raise ValueError("Complete cached research trades required")
    identity = {"dataset_sha256": report["dataset_sha256"], "query": query,
        "transform_sha256": digest_file(__file__), "rules": RULE_VERSION}
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    metadata = output / "trade-index.json"
    with FileLock(output / "trade-index.lock"):
        if metadata.exists():
            value = json.loads(metadata.read_text())
            if value.get("identity") == identity:
                path = (output / value["file"]).resolve()
                if not path.is_relative_to(output.resolve()) or digest_file(path) != value["sha256"]:
                    raise ValueError("Research print index corrupt")
                return {**value, "cache_reused": True}
        temporary = output / "prints.build.sqlite3"
        temporary.unlink(missing_ok=True)
        count = eligible = 0
        try:
            with sqlite3.connect(temporary) as db:
                db.execute("PRAGMA cache_size=-4096")
                db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY,symbol TEXT,kind TEXT,timestamp_ns INTEGER,available_us INTEGER,event TEXT)")
                buffer = []
                for ns, raw in raw_records(ingestor, query, report):
                    event = normalized_research_trade(raw, ns, query["symbol"])
                    count += 1
                    eligible += event.payload["research_eligible"]
                    buffer.append((count, query["symbol"], "trade", ns, (ns + 999) // 1000, event.model_dump_json()))
                    if len(buffer) == 2048:
                        db.executemany("INSERT INTO events VALUES (?,?,?,?,?,?)", buffer)
                        buffer.clear()
                        db.commit()
                db.executemany("INSERT INTO events VALUES (?,?,?,?,?,?)", buffer)
                db.execute("CREATE INDEX event_visibility ON events(symbol,kind,available_us,timestamp_ns,id)")
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Research print database invalid")
            with temporary.open("rb") as stream:
                os.fsync(stream.fileno())
            checksum = digest_file(temporary)
            final = output / f"research-prints-{checksum}.sqlite3"
            os.replace(temporary, final)
            sync_directory(output)
            value = {"usage": "RESEARCH_ONLY", "identity": identity, "file": final.name,
                "sha256": checksum, "records": count, "eligible": eligible, "cache_reused": False,
                "normalization": "Tape-specific minute price-eligible prints; original codes retained. Not a production filter change or receipt proof."}
            atomic_json(metadata, value)
            return value
        finally:
            temporary.unlink(missing_ok=True)


class ResearchTape:
    """Composition: original quotes, separate research prints, reconstructed minute features."""

    def __init__(self, raw_tape, request, artifacts, clock):
        self.raw = raw_tape.fork(clock)
        self.settings, self.exchange = raw_tape.settings, raw_tape.exchange
        self.manifest, self.request, self.artifacts, self.clock = raw_tape.manifest, request, artifacts, clock
        self.readers, self.prints, self.failures = {}, {}, {}
        self.execution_reference_ready = False
        self.reference_blockers = ["MISSING_HALT_LULD_COVERAGE", "UNSUPPORTED_CORPORATE_ACTION_COVERAGE"]
        # No independently enrolled reference adapter exists. Metadata flags cannot change this.
        self._bar_cache = {}

    def fork(self, clock):
        return type(self)(self.raw, self.request, self.artifacts, clock)

    def current_time(self):
        return self.clock

    def set_clock(self, value):
        if value < self.clock:
            raise ValueError("Research clock cannot move backwards")
        self.clock = value

    def status(self):
        return self.exchange.status(self.clock)

    def halted(self, symbol, at=None):
        return not self.execution_reference_ready or self.raw.halted(symbol, at or self.clock)

    def _artifact(self, symbol):
        day = self.clock.astimezone(EASTERN).date().isoformat()
        try:
            return self.artifacts[(day, symbol)]
        except KeyError as exc:
            raise HistoricalDataUnavailable("MISSING_REAL_SESSION_DATA") from exc

    def _fail(self, symbol, code):
        self.failures[code] = self.failures.get(code, 0) + 1
        raise HistoricalDataUnavailable(f"{symbol}: {code}")

    def _reader(self, symbol):
        artifact = self._artifact(symbol)
        key = (artifact["date"], symbol)
        if key not in self.readers:
            self.readers = {key: ResearchFeatureReader(artifact["directory"]), **{k: v for k, v in self.readers.items() if k[0] == key[0]}}
        return self.readers[key]

    def _print_tape(self, symbol):
        item = self._artifact(symbol)
        key = (item["date"], symbol)
        if key not in self.prints:
            self.prints = {k: v for k, v in self.prints.items() if k[0] == key[0]}
            self.prints[key] = IndexedMonthlyTapeProvider(self.settings, {"usage": "RESEARCH_ONLY"}, Path(item["directory"]) / item["prints"]["file"], self.clock)
        return self.prints[key]

    def latest(self, symbol, kind, eligible=False):
        delay = timedelta(milliseconds=self.request.data_delivery_delay_ms)
        source = self._print_tape(symbol) if kind == "trade" else self.raw
        source.clock = self.clock - delay
        event = source.latest(symbol, kind, eligible=eligible)
        if event is None:
            return None
        return event.model_copy(update={"available_at": event.available_at + delay})

    def execution_events(self, start, end, symbol):
        delay = timedelta(milliseconds=self.request.data_delivery_delay_ms)
        streams = [self.raw.iter_events(symbol, "quote", start=start-delay, end=end-delay), self._print_tape(symbol).iter_events(symbol, "trade", start=start-delay, end=end-delay)]
        for event in merge(*streams, key=lambda e: (e.available_at, e.timestamp, e.kind)):
            yield event.model_copy(update={"available_at": event.available_at + delay})

    async def list_tradable_symbols(self):
        if self.request.universe_mode != "FIXED":
            raise HistoricalDataUnavailable("POINT_IN_TIME_RESEARCH_UNIVERSE_UNAVAILABLE")
        return list(self.request.symbols)

    async def capability(self):
        result = await self.raw.capability()
        result.status_label = "Hypothetical research inputs"
        result.message = "Research-only approximations; never verified execution"
        return result

    async def entitlement_test(self):
        return await self.capability()

    async def get_quote(self, symbol):
        if symbol not in self.request.symbols and (self.clock.astimezone(EASTERN).date().isoformat(), symbol) not in self.artifacts:
            return self._fail(symbol, "MISSING_BENCHMARK_DATA")
        q = self.latest(symbol, "quote", eligible=True)
        t = self.latest(symbol, "trade", eligible=True)
        if q is None or t is None:
            return self._fail(symbol, "MISSING_QUOTE_OR_ELIGIBLE_PRINT")
        for kind, event in (("quotes", q), ("trades", t)):
            if not 0 <= (self.clock-event.timestamp).total_seconds() <= self.settings.freshness_thresholds_seconds[kind]:
                return self._fail(symbol, "DATA_STALE")
        if not q.payload.get("conditions") or set(q.payload["conditions"]) - {"R", "@"}:
            return self._fail(symbol, "UNSUPPORTED_QUOTE_CONDITIONS")
        bid, ask = q.payload["bid"], q.payload["ask"]
        if not 0 < bid <= ask:
            return self._fail(symbol, "INVALID_QUOTE")
        if self.request.volume_approximation == "NONE":
            return self._fail(symbol, "MISSING_PRODUCTION_SNAPSHOT_VOLUMES")
        reader = self._reader(symbol)
        cutoff = min(pd.Timestamp(self.clock-timedelta(milliseconds=self.request.data_delivery_delay_ms)).value, reader.manifest["session_close_ns"])
        if cutoff < reader.manifest["session_open_ns"]:
            return self._fail(symbol, "NO_SESSION_VOLUME_YET")
        volume = reader.asof(symbol, pd.Timestamp(cutoff, tz="UTC"))["regular_session_volume"]
        if not volume or not volume["all_conditions_supported"]:
            return self._fail(symbol, "INCOMPLETE_RESEARCH_VOLUME")
        day = self.clock.astimezone(EASTERN).date()
        previous, _ = self._prior_history(symbol, day)
        if len(previous) < 20 or not self.request.allow_final_rest_warmup:
            return self._fail(symbol, "MISSING_OR_UNDECLARED_FINAL_REST_WARMUP")
        return Quote(symbol=symbol, bid=bid, ask=ask, last=round((bid+ask)/2, 4), volume=volume["known_volume"], avg_volume=previous[max(previous)], timestamp=q.timestamp, source="alpaca")

    def _prior_history(self, symbol, day):
        key = (day, symbol)
        if key not in self._bar_cache:
            volumes, bars = {}, []
            self.raw.clock = self.clock-timedelta(milliseconds=max(self.request.data_delivery_delay_ms, self.request.bar_publication_delay_ms))
            for event in self.raw.visible_bars(symbol):
                date = event.timestamp.astimezone(EASTERN).date()
                if date < day:
                    volumes[date] = volumes.get(date, 0) + int(event.payload["volume"])
                    bars.append(Bar(symbol=symbol, timestamp=event.timestamp+timedelta(minutes=1), **{k: event.payload[k] for k in ("open", "high", "low", "close", "volume")}))
                    bars = bars[-1000:]
            self._bar_cache = {k: v for k, v in self._bar_cache.items() if k[0] == day}
            self._bar_cache[key] = (volumes, bars)
        return self._bar_cache[key]

    async def get_bars(self, symbol, timeframe="1Min", limit=60):
        if timeframe not in {"1Min", "1m"} or not 1 <= limit <= 1000:
            return self._fail(symbol, "UNSUPPORTED_RESEARCH_TIMEFRAME")
        try:
            reader = self._reader(symbol)
        except HistoricalDataUnavailable:
            return self._fail(symbol, "MISSING_BENCHMARK_DATA")
        cutoff = min(pd.Timestamp(self.clock-timedelta(milliseconds=self.request.bar_publication_delay_ms)).value, reader.manifest["session_close_ns"])
        today = []
        if cutoff >= reader.manifest["session_open_ns"]:
            today = reader.asof(symbol, pd.Timestamp(cutoff, tz="UTC"), limit)["bars"]
        if any(not bar["feature_usable_for_research"] for bar in today):
            return self._fail(symbol, "AMBIGUOUS_OR_MISSING_RESEARCH_BAR")
        if any(b["interval_start_ns"]-a["interval_start_ns"] != 60_000_000_000 for a, b in pairwise(today)):
            return self._fail(symbol, "MISSING_RESEARCH_BAR_INTERVAL")
        bars = [Bar(symbol=symbol, timestamp=pd.Timestamp(b["available_ns"], tz="UTC").to_pydatetime(), **{k: b[k] for k in ("open", "high", "low", "close", "volume")}) for b in today]
        if len(bars) < limit:
            if not self.request.allow_final_rest_warmup:
                return self._fail(symbol, "UNDECLARED_FINAL_REST_WARMUP")
            _, prior = self._prior_history(symbol, self.clock.astimezone(EASTERN).date())
            bars = (prior+bars)[-limit:]
        if not bars:
            return self._fail(symbol, "NO_CLOSED_RESEARCH_BARS")
        if self.clock >= self.status().regular_open+timedelta(minutes=1, milliseconds=self.request.bar_publication_delay_ms) and (self.clock-bars[-1].timestamp).total_seconds() > self.settings.freshness_thresholds_seconds["bars"] + self.request.bar_publication_delay_ms/1000:
            return self._fail(symbol, "DATA_STALE")
        return bars
