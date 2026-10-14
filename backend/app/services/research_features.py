"""Offline raw-event reconstruction. No HTTP, brokers, production overrides or gate changes."""

import json
import os
import sqlite3
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
from filelock import FileLock

from app.adapters.market_data.monthly import MonthlyTapeProvider
from app.domain.historical_features import MINUTE_NS, RULE_SOURCE, RULE_VERSION, TradeFeatureBuilder
from app.domain.monthly import fingerprint
from app.services.historical_ingestion import atomic_json, digest_file, sync_directory
from app.services.market_clock import MarketClock


def raw_records(ingestor, query, report):
    start, end = (pd.Timestamp(query["params"][key]).value for key in ("start", "end"))
    previous = None
    for part in report["parts"]:
        path = ingestor.location(query) / part["path"]
        for batch in pq.ParquetFile(path).iter_batches(batch_size=2048):
            for record in batch.to_pylist():
                ns = record["timestamp_ns"]
                raw = json.loads(record["raw_json"])
                stamp = pd.Timestamp(raw["t"])
                if record["symbol"] != query["symbol"] or record["kind"] != query["kind"] or stamp.tzinfo is None or stamp.value != ns or pd.Timestamp(record["source_timestamp"]).value != ns or not start <= ns <= end:
                    raise ValueError("Research raw identity/timestamp mismatch")
                if previous is not None and ns < previous:
                    raise ValueError("Unsorted research source")
                previous = ns
                if ns < end:
                    yield ns, raw


def reconstruct_session(settings, ingestor, archive_dir, session_date, symbol, output_dir, tape=None, feed="sip"):
    exchange = MarketClock(settings).calendar
    day = pd.Timestamp(session_date)
    if not exchange.is_session(day):
        raise ValueError("No exchange session on selected historical date")
    start, end = exchange.session_open(day), exchange.session_close(day)
    tape = tape or MonthlyTapeProvider.load(settings, Path(archive_dir), start.to_pydatetime())
    if feed not in {"sip", "iex"} or tape.manifest.get("real_data") is not True or tape.manifest.get("source") != "alpaca" or tape.manifest.get("feed") != feed:
        raise ValueError("Research requires real cached SIP data, not demo/IEX substitution")
    reports, queries = {}, {}
    for kind in ("bars", "trades"):
        query = ingestor.query(symbol, kind, start.to_pydatetime(), end.to_pydatetime(), feed)
        report = ingestor.inspect(query)
        if report["status"] != "DOWNLOAD_COMPLETE":
            raise ValueError(f"Complete cached {symbol} {kind} unavailable")
        source = next((r for r in tape.manifest.get("raw_datasets", []) if r["query"] == query), None)
        if source is None or source["dataset_sha256"] != report["dataset_sha256"]:
            raise ValueError("Raw research data differs from execution archive provenance")
        reports[kind], queries[kind] = report, query
    identity = {"source_manifest_sha256": fingerprint(tape.manifest), "datasets": {k: r["dataset_sha256"] for k, r in reports.items()}, "session_date": str(session_date), "symbol": symbol, "transform_sha256": fingerprint({"builder": digest_file(Path(__file__).parents[1] / "domain" / "historical_features.py"), "writer": digest_file(__file__), "rule_version": RULE_VERSION})}
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    metadata_path = output / "research-manifest.json"
    with FileLock(output / "research.lock"):
        if metadata_path.exists():
            old = json.loads(metadata_path.read_text())
            if old.get("identity") == identity:
                path = (output / old["file"]["path"]).resolve()
                if not path.is_relative_to(output.resolve()) or digest_file(path) != old["file"]["sha256"]:
                    raise ValueError("Cached research feature checksum/path mismatch")
                return {**old, "cache_reused": True}
        temporary = output / "research.build.sqlite3"
        temporary.unlink(missing_ok=True)
        builder = TradeFeatureBuilder(symbol, start.value, end.value)
        comparison = {"rest_minutes": 0, "reconstructed_minutes": 0, "missing_minutes": 0, "unusable_minutes": 0, "matched_fields": {key: 0 for key in ("open", "high", "low", "close", "volume")}, "mismatch_examples": []}
        try:
            with sqlite3.connect(temporary) as db:
                db.execute("PRAGMA cache_size=-8192")
                db.execute("PRAGMA temp_store=FILE")
                db.execute("CREATE TABLE minutes (symbol TEXT,interval_ns INTEGER,available_ns INTEGER,payload TEXT,PRIMARY KEY(symbol,interval_ns))")
                db.execute("CREATE TABLE volume_prefix (symbol TEXT,available_ns INTEGER,source_ns INTEGER,known_volume INTEGER,complete INTEGER,PRIMARY KEY(symbol,available_ns))")
                buffer = []
                for ns, raw in raw_records(ingestor, queries["trades"], reports["trades"]):
                    closed = builder.observe(raw, ns)
                    if closed:
                        db.execute("INSERT INTO minutes VALUES (?,?,?,?)", (symbol, closed["interval_start_ns"], closed["available_ns"], json.dumps(closed, allow_nan=False)))
                    prefix = builder.prefix((ns + 999) // 1000 * 1000)
                    buffer.append((symbol, prefix["available_ns"], ns, prefix["known_regular_session_volume"], int(prefix["all_conditions_supported"])))
                    if len(buffer) == 2048:
                        db.executemany("INSERT OR REPLACE INTO volume_prefix VALUES (?,?,?,?,?)", buffer)
                        buffer.clear()
                        db.commit()
                db.executemany("INSERT OR REPLACE INTO volume_prefix VALUES (?,?,?,?,?)", buffer)
                last = builder.completed(end.value)
                if last:
                    db.execute("INSERT INTO minutes VALUES (?,?,?,?)", (symbol, last["interval_start_ns"], last["available_ns"], json.dumps(last, allow_nan=False)))
                for ns, rest in raw_records(ingestor, queries["bars"], reports["bars"]):
                    comparison["rest_minutes"] += 1
                    row = db.execute("SELECT payload FROM minutes WHERE symbol=? AND interval_ns=?", (symbol, ns)).fetchone()
                    if row is None:
                        comparison["missing_minutes"] += 1
                        continue
                    minute = json.loads(row[0])
                    if not minute["feature_usable_for_research"]:
                        comparison["unusable_minutes"] += 1
                    differences = {}
                    for key, raw_key in (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"), ("volume", "v")):
                        if minute[key] is not None and abs(minute[key] - rest[raw_key]) <= (0 if key == "volume" else 1e-8):
                            comparison["matched_fields"][key] += 1
                        else:
                            differences[key] = {"reconstructed": minute[key], "final_rest": rest[raw_key]}
                    if differences and len(comparison["mismatch_examples"]) < 5:
                        comparison["mismatch_examples"].append({"interval_start_ns": ns, "differences": differences})
                comparison["reconstructed_minutes"] = db.execute("SELECT COUNT(*) FROM minutes").fetchone()[0]
                comparison["expected_regular_minutes"] = (end.value - start.value) // MINUTE_NS
                comparison["missing_regular_intervals"] = max(0, comparison["expected_regular_minutes"] - comparison["reconstructed_minutes"])
                comparison["missing_rest_regular_intervals"] = max(0, comparison["expected_regular_minutes"] - comparison["rest_minutes"])
                comparison["full_regular_session_interval_coverage"] = comparison["reconstructed_minutes"] == comparison["rest_minutes"] == comparison["expected_regular_minutes"] and comparison["missing_minutes"] == 0
                db.execute("CREATE INDEX minute_visible ON minutes(symbol,available_ns)")
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Research database integrity failed")
            with temporary.open("rb") as stream:
                os.fsync(stream.fileno())
            checksum = digest_file(temporary)
            final = output / f"research-features-{checksum}.sqlite3"
            os.replace(temporary, final)
            sync_directory(output)
            result = {"format": "research-features-v1", "usage": "RESEARCH_ONLY", "identity": identity, "file": {"path": final.name, "sha256": checksum}, "session_date": str(session_date), "symbol": symbol, "session_open_ns": start.value, "session_close_ns": end.value, "cache_reused": False, "network_requests": 0, "execution_verified": False, "official_validation": "INVALID", "rule_source": RULE_SOURCE, "rule_version": RULE_VERSION, "rules_asof_session_proven": False, "comparison": comparison, "trade_quality": builder.totals, "limitations": ["Raw REST trades may already contain later corrections/cancellations; original reception and sequence order absent", "Completed-minute visibility uses an exchange-time assumption, not proven vendor bar publication", "RTH cumulative volume is NOT production dailyBar or prevDailyBar; premarket/after-hours inputs absent", "Current supplier condition rules are pinned for diagnostics, not proven to be the rules deployed on the session date", "Missing/unknown conditions and missing intervals are not filled synthetically", "Matching final REST bars does not establish point-in-time validity"], "net_pnl": None}
            atomic_json(metadata_path, result)
            return result
        finally:
            temporary.unlink(missing_ok=True)


class ResearchFeatureReader:
    """Diagnostics only; deliberately does not implement MarketDataProvider or a broker API."""

    def __init__(self, directory):
        directory = Path(directory)
        self.manifest = json.loads((directory / "research-manifest.json").read_text())
        if self.manifest.get("format") != "research-features-v1" or self.manifest.get("usage") != "RESEARCH_ONLY":
            raise ValueError("Not a research feature archive")
        item = self.manifest["file"]
        self.path = (directory / item["path"]).resolve()
        if not self.path.is_relative_to(directory.resolve()) or digest_file(self.path) != item["sha256"]:
            raise ValueError("Research feature checksum/path mismatch")

    def asof(self, symbol, clock, limit=60):
        stamp = pd.Timestamp(clock)
        if stamp.tzinfo is None:
            raise ValueError("Research clock must include timezone")
        if symbol != self.manifest["symbol"] or not self.manifest["session_open_ns"] <= stamp.value <= self.manifest["session_close_ns"]:
            raise ValueError("Research clock/symbol outside archive scope")
        if not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("Research bar limit outside bounded range")
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            bars = [json.loads(r[0]) for r in db.execute("SELECT payload FROM minutes WHERE symbol=? AND available_ns<=? ORDER BY interval_ns DESC LIMIT ?", (symbol, stamp.value, limit))]
            prefix = db.execute("SELECT source_ns,available_ns,known_volume,complete FROM volume_prefix WHERE symbol=? AND available_ns<=? ORDER BY available_ns DESC LIMIT 1", (symbol, stamp.value)).fetchone()
            return {"mode": "RESEARCH_FEATURE_DIAGNOSTIC", "execution_verified": False, "clock_ns": stamp.value, "bars": list(reversed(bars)), "regular_session_volume": {"source_timestamp_ns": prefix[0], "available_ns": prefix[1], "known_volume": prefix[2], "all_conditions_supported": bool(prefix[3]), "observation_age_seconds": (stamp.value - prefix[1]) / 1e9} if prefix else None}
        finally:
            db.close()
