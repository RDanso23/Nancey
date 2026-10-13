"""Convert verified raw Parquet pages to a bounded-memory, indexed event archive."""

import json
import math
import os
import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
from filelock import FileLock

from app.services.historical_ingestion import atomic_json, digest_file, sync_directory
from app.services.market_clock import EASTERN, MarketClock
from app.services.monthly_data import AlpacaHistoricalReader

SIZE_REFERENCE = "https://github.com/alpacahq/alpaca-skills/blob/main/skills/broker-api/market-data/SKILL.md"
MISSING_CAPABILITIES = [
    "Point-in-time bar publication/revision and trade correction/reception history",
    "As-of production daily/previous-session snapshot volumes",
    "Historical production screener membership and security master",
    "Complete historical halt/LULD log",
    "Complete corporate-action coverage and supported entitlement handling",
    "Timestamped production news/SEC/macro inputs where used",
    "Independent pre-period model provenance for Historical-As-Of validation",
    "Historical option contracts (equity archive only)",
]


def acquisition_plan(settings, request):
    start, end = request.dates()
    calendar = MarketClock(settings).calendar
    sessions = calendar.sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))
    if not len(sessions) or end >= datetime.now(EASTERN).date():
        raise ValueError("Choose a completed historical exchange session/month")
    warmup = calendar.sessions_window(calendar.previous_session(sessions[0]), -20)
    return [(calendar.session_open(day).to_pydatetime(), calendar.session_close(day).to_pydatetime(), ("bars",)) for day in warmup] + [(calendar.session_open(day).to_pydatetime(), calendar.session_close(day).to_pydatetime(), ("bars", "quotes", "trades")) for day in sessions]


def convert_archive(ingestor, queries, directory, month):
    """No HTTP, invented universe, inferred publication proof or executable flags."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(directory / "conversion.lock"):
        temporary = directory / "events.build.sqlite3"
        temporary.unlink(missing_ok=True)
        coverage, sources = [], []
        count = 0
        try:
            with sqlite3.connect(temporary) as db:
                db.execute("PRAGMA temp_store=FILE")
                db.execute("PRAGMA cache_size=-8192")
                db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, kind TEXT NOT NULL, timestamp_ns INTEGER NOT NULL, available_us INTEGER NOT NULL, event TEXT NOT NULL)")
                for query in queries:
                    report = ingestor.inspect(query)
                    if report["status"] != "DOWNLOAD_COMPLETE":
                        raise ValueError(f"Incomplete raw dataset: {query['symbol']} {query['kind']}")
                    if query["kind"] not in {"bars", "quotes", "trades"} or query["feed"] != "sip":
                        raise ValueError("Execution archive requires real SIP bars/quotes/trades")
                    start, end = (pd.Timestamp(query["params"][key]) for key in ("start", "end"))
                    last_ns = None
                    first_ns = None
                    max_gap = 0
                    regular_count, boundary_count, invalid_quotes = 0, 0, 0
                    bar_minutes = set()
                    for part in report["parts"]:
                        path = ingestor.location(query) / part["path"]
                        for batch in pq.ParquetFile(path).iter_batches(batch_size=2048):
                            inserts = []
                            for record in batch.to_pylist():
                                raw = json.loads(record["raw_json"])
                                stamp = pd.Timestamp(raw["t"])
                                ns = stamp.value
                                if stamp.tzinfo is None or not start <= stamp <= end:
                                    raise ValueError("Archive timestamp outside dataset query")
                                if record["symbol"] != query["symbol"] or record["kind"] != query["kind"] or record["timestamp_ns"] != ns or pd.Timestamp(record["source_timestamp"]).value != ns:
                                    raise ValueError("Parquet identity/timestamp mismatch")
                                if last_ns is not None and ns < last_ns:
                                    raise ValueError("Unsorted historical pages")
                                if ns == end.value:
                                    boundary_count += 1
                                    continue  # API end is inclusive; exchange close is not an entry interval.
                                event = AlpacaHistoricalReader.event(query["symbol"], query["kind"], raw)
                                numeric = {"bars": ("o", "h", "l", "c", "v"), "quotes": ("bp", "ap", "bs", "as"), "trades": ("p", "s")}[query["kind"]]
                                if any(not math.isfinite(float(raw[k])) or float(raw[k]) < 0 for k in numeric):
                                    raise ValueError("Nonfinite/negative historical prices or sizes")
                                if query["kind"] == "bars":
                                    if ns % 60_000_000_000 or not 0 < raw["l"] <= min(raw["o"], raw["c"]) <= max(raw["o"], raw["c"]) <= raw["h"]:
                                        raise ValueError("Invalid historical candle")
                                    if ns in bar_minutes:
                                        raise ValueError("Duplicate final minute bars; revision availability unknown")
                                    bar_minutes.add(ns)
                                if query["kind"] == "quotes":
                                    invalid_quotes += not (0 < raw["bp"] <= raw["ap"])
                                    # Supplier documents shares starting 2025-11-03. Earlier units need a separate adapter.
                                    if stamp.date().isoformat() >= "2025-11-03":
                                        event.payload.update(bid_size_shares=raw["bs"], ask_size_shares=raw["as"], size_units="shares", size_reference=SIZE_REFERENCE)
                                event.payload.update(source_timestamp_ns=ns, availability_policy="exchange timestamp rounded up; reception/publication not proven")
                                max_gap = max(max_gap, ns - (last_ns if last_ns is not None else start.value))
                                first_ns = ns if first_ns is None else first_ns
                                last_ns = ns
                                regular_count += 1
                                inserts.append((event.symbol, event.kind, ns, pd.Timestamp(event.available_at).value // 1000, event.model_dump_json()))
                            db.executemany("INSERT INTO events(symbol,kind,timestamp_ns,available_us,event) VALUES (?,?,?,?,?)", inserts)
                        db.commit()
                    max_gap = max(max_gap, end.value - (last_ns if last_ns is not None else start.value))
                    coverage.append({"symbol": query["symbol"], "kind": query["kind"], "start": start.isoformat(), "end": end.isoformat(), "records": regular_count, "excluded_close_boundary_records": boundary_count, "first_timestamp_ns": first_ns, "last_timestamp_ns": last_ns, "max_gap_seconds": max_gap / 1e9, "expected_minutes": int((end - start).total_seconds() / 60) if query["kind"] == "bars" else None, "invalid_quote_records": invalid_quotes})
                    count += regular_count
                    sources.append({"query": query, "dataset_sha256": report["dataset_sha256"], "record_count": report["record_count"]})
                db.execute("CREATE INDEX event_lookup ON events(symbol,kind,available_us,timestamp_ns,id)")
                db.execute("CREATE INDEX event_time ON events(available_us,timestamp_ns,symbol,kind,id)")
                db.execute("CREATE INDEX event_session ON events(symbol,kind,timestamp_ns)")
                db.execute("CREATE INDEX event_kind ON events(kind,available_us,timestamp_ns)")
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Execution archive database integrity failed")
            with temporary.open("rb") as stream:
                os.fsync(stream.fileno())
            checksum = digest_file(temporary)
            final = directory / f"events-{checksum}.sqlite3"
            os.replace(temporary, final)
            sync_directory(directory)
            manifest = {"format": "indexed-events-v1", "month": month, "source": "alpaca", "real_data": True, "feed": "sip", "files": [{"path": final.name, "sha256": checksum}], "event_count": count, "coverage": coverage, "raw_datasets": sources, "quality": {"raw_unadjusted": True, "point_in_time_bars": False, "historical_halts_complete": False, "corporate_actions_complete": False}, "universe": {}, "status": "CONVERTED_NOT_EXECUTABLE", "official_validation": "INVALID", "missing_capabilities": MISSING_CAPABILITIES, "net_pnl": None}
            atomic_json(directory / "manifest.json", manifest)
            return manifest
        finally:
            temporary.unlink(missing_ok=True)
