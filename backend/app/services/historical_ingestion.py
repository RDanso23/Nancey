"""Resumable, page-partitioned raw Parquet acquisition; not executable provenance."""

import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from filelock import FileLock

from app.services.historical_requests import DATA_HOST, CacheIntegrityError, resolve_cache_directory


def digest_file(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def atomic_json(path, data):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as stream:
        json.dump(data, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    sync_directory(path.parent)


def sync_directory(path):
    if hasattr(os, "O_DIRECTORY"):
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def dataset_digest(parts):
    return hashlib.sha256(json.dumps([part["sha256"] for part in parts]).encode()).hexdigest()


def extract_rows(body, kind):
    key = "corporate_actions" if kind == "corporate_actions" else kind
    rows = body.get(key)
    if isinstance(rows, dict) and kind == "corporate_actions":
        rows = [
            {"corporate_action_type": name, **row} for name, items in rows.items() for row in items
        ]
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"Invalid {kind} response schema; completeness cannot be established")
    return rows


def raw_record(symbol, kind, row, start, end):
    stamp = row.get("t") if kind in {"bars", "quotes", "trades"} else row.get("created_at")
    ns = None
    if stamp is not None:
        at = pd.Timestamp(stamp)
        if at.tzinfo is None:
            raise ValueError("Naive historical timestamp")
        if not pd.Timestamp(start) <= at <= pd.Timestamp(end):
            raise ValueError("Historical record outside the requested interval")
        ns = at.value
    if kind in {"bars", "quotes", "trades"} and ns is None:
        raise ValueError("Missing historical event timestamp")
    return {
        "symbol": symbol,
        "kind": kind,
        "timestamp_ns": ns,
        "source_timestamp": stamp,
        "raw_json": json.dumps(row, sort_keys=True, allow_nan=False),
    }


class HistoricalDatasetIngestor:
    def __init__(self, reader, directory):
        self.reader = reader
        self.directory = resolve_cache_directory(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def query(symbol, kind, start, end, feed):
        if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}", symbol):
            raise ValueError("Invalid historical symbol")
        if feed not in {"sip", "iex"}:
            raise ValueError("Unsupported historical feed")
        params = {"start": start.isoformat(), "end": end.isoformat(), "sort": "asc"}
        if kind in {"bars", "quotes", "trades"}:
            path = f"/v2/stocks/{symbol}/{kind}"
            params.update(feed=feed, limit=10000, asof="-")
            if kind == "bars":
                params.update(timeframe="1Min", adjustment="raw")
        elif kind == "news":
            path = "/v1beta1/news"
            params.update(symbols=symbol, limit=50, include_content="true")
        elif kind == "corporate_actions":
            path = "/v1/corporate-actions"
            params.update(
                start=start.date().isoformat(),
                end=end.date().isoformat(),
                symbols=symbol,
                limit=1000,
            )
        else:
            raise ValueError("Unsupported acquisition capability")
        return {
            "provider": "alpaca",
            "feed": feed if kind in {"bars", "quotes", "trades"} else "provider_reference",
            "symbol": symbol,
            "kind": kind,
            "url": DATA_HOST + path,
            "params": params,
            "adjustment_policy": "raw" if kind == "bars" else "none",
            "symbol_mapping_policy": "exact ticker (asof=-); no fabricated historical security ID",
        }

    def location(self, query):
        key = hashlib.sha256(json.dumps(query, sort_keys=True).encode()).hexdigest()
        return self.directory / key

    def inspect(self, query):
        directory = self.location(query)
        path = directory / "dataset.json"
        if not path.exists():
            return {"query": query, "status": "MISSING", "record_count": 0, "parts": []}
        report = json.loads(path.read_text())
        if report.get("query") != query:
            raise CacheIntegrityError("Dataset query identity mismatch")
        for part in report["parts"]:
            file = directory / part["path"]
            if (
                file.parent != directory
                or file.suffix != ".parquet"
                or not file.exists()
                or digest_file(file) != part["sha256"]
            ):
                raise CacheIntegrityError("Historical Parquet checksum/path failed")
            if pq.read_metadata(file).num_rows != part["record_count"]:
                raise CacheIntegrityError("Historical Parquet row count failed")
        if sum(part["record_count"] for part in report["parts"]) != report["record_count"]:
            raise CacheIntegrityError("Historical dataset record counts disagree")
        expected = dataset_digest(report["parts"]) if report.get("checksum_policy") == "content-parts-v2" else hashlib.sha256(json.dumps(report["parts"], sort_keys=True).encode()).hexdigest()
        if report.get("dataset_sha256") != expected:
            raise CacheIntegrityError("Historical aggregate dataset checksum failed")
        return report

    async def download(self, symbol, kind, start, end, feed="sip"):
        query = self.query(symbol, kind, start, end, feed)
        directory = self.location(query)
        directory.mkdir(exist_ok=True)
        # File lock protects an entire dataset, including checkpoint advancement.
        import asyncio

        from filelock import Timeout

        lock = FileLock(directory / "download.lock", thread_local=False)
        deadline = (
            asyncio.get_running_loop().time()
            + self.reader.settings.nancy_historical_max_wait_seconds
        )
        while True:
            try:
                await asyncio.to_thread(lock.acquire, timeout=0)
                break
            except Timeout:
                if asyncio.get_running_loop().time() >= deadline:
                    raise RuntimeError(
                        "Historical dataset download already active; wait budget exhausted"
                    )
                await asyncio.sleep(0.1)
        try:
            report = self.inspect(query)
            if report["status"] in {"DOWNLOAD_COMPLETE", "NO_RECORDS"}:
                return report
            report.update(
                status="DOWNLOADING",
                completeness="pagination only; not point-in-time execution proof",
                downloaded_at=datetime.now(UTC).isoformat(),
                model_provenance="not supplied",
                timestamp_policy="original nanoseconds retained; publication/revision availability not inferred",
            )
            report.setdefault("seen_tokens", [])
            token = report.get("next_page_token")
            while True:
                params = dict(query["params"])
                if token:
                    params["page_token"] = token
                response = await self.reader.response(query["url"], params)
                body = response.json()
                rows = extract_rows(body, kind)
                next_token = body.get("next_page_token")
                if next_token and (
                    not isinstance(next_token, str) or next_token in report["seen_tokens"]
                ):
                    raise ValueError("Repeated or malformed pagination token; incomplete dataset")
                records = [raw_record(symbol, kind, row, start, end) for row in rows]
                schema = pa.schema(
                    [
                        ("symbol", pa.string()),
                        ("kind", pa.string()),
                        ("timestamp_ns", pa.int64()),
                        ("source_timestamp", pa.string()),
                        ("raw_json", pa.string()),
                    ]
                )
                part = directory / f"page-{len(report['parts']):06d}.parquet"
                temporary = part.with_suffix(".tmp")
                pq.write_table(
                    pa.Table.from_pylist(records, schema=schema), temporary, compression="zstd"
                )
                with temporary.open("rb") as stream:
                    os.fsync(stream.fileno())
                os.replace(temporary, part)
                sync_directory(directory)
                report["parts"].append(
                    {
                        "path": part.name,
                        "sha256": digest_file(part),
                        "record_count": len(rows),
                        "downloaded_at": datetime.now(UTC).isoformat(),
                        "request_page_token": token,
                    }
                )
                report["record_count"] += len(rows)
                report["checksum_policy"] = "content-parts-v2"
                report["dataset_sha256"] = dataset_digest(report["parts"])
                report["next_page_token"] = next_token
                if next_token:
                    report["seen_tokens"].append(next_token)
                report["status"] = (
                    "DOWNLOADING"
                    if next_token
                    else "DOWNLOAD_COMPLETE"
                    if report["record_count"]
                    else "NO_RECORDS"
                )
                atomic_json(directory / "dataset.json", report)
                if not next_token:
                    return report
                token = next_token
        finally:
            await asyncio.to_thread(lock.release)
