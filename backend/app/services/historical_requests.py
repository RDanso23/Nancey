"""Read-only historical requests with a checked cache and cross-process budgets."""

import asyncio
import hashlib
import json
import random
import re
import sqlite3
import time
import zlib
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
from filelock import FileLock, Timeout

DATA_HOST = "https://data.alpaca.markets"
HISTORICAL_PATH = re.compile(r"^/v2/stocks(?:/[A-Z0-9.\-]+)?/(bars|quotes|trades)$")
PACKAGE_ROOT = Path(__file__).resolve().parents[2]
CACHE_ROOT = PACKAGE_ROOT.parent if PACKAGE_ROOT.name == "backend" else PACKAGE_ROOT


def resolve_cache_directory(directory):
    path = Path(directory).expanduser()
    return (path if path.is_absolute() else CACHE_ROOT / path).resolve()


class HistoricalRequestError(RuntimeError):
    pass


class CacheIntegrityError(HistoricalRequestError):
    pass


class HistoricalRequestStore:
    def __init__(self, directory, now=time.time):
        self.directory = resolve_cache_directory(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / "locks").mkdir(exist_ok=True)
        self.path = self.directory / "requests.sqlite3"
        self.now = now
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS buckets (
                    name TEXT PRIMARY KEY, tokens REAL NOT NULL, updated REAL NOT NULL,
                    blocked_until REAL NOT NULL DEFAULT 0, learned_rpm REAL);
                CREATE TABLE IF NOT EXISTS pages (
                    key TEXT PRIMARY KEY, payload BLOB NOT NULL, sha256 TEXT NOT NULL,
                    downloaded_at TEXT NOT NULL);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA busy_timeout=30000")
        try:
            with db:
                yield db
        finally:
            db.close()

    def reserve(self, endpoint, rpm, endpoint_rpm, domain="market_data"):
        # A capacity of one prevents bursts across processes sharing this database.
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = self.now()
            states = []
            for name, configured in ((domain, rpm), (domain + ":" + endpoint, endpoint_rpm)):
                row = db.execute(
                    "SELECT tokens,updated,blocked_until,learned_rpm FROM buckets WHERE name=?",
                    (name,),
                ).fetchone()
                tokens, updated, blocked, learned = row or (1.0, now, 0.0, None)
                rate = min(configured, learned or configured) / 60
                tokens = min(1.0, tokens + max(0.0, now - updated) * rate)
                wait = max(0.0, blocked - now, (1.0 - tokens) / rate)
                states.append((name, tokens, blocked, learned, wait))
            delay = max(s[-1] for s in states)
            for name, tokens, blocked, learned, _ in states:
                db.execute(
                    "INSERT OR REPLACE INTO buckets VALUES (?,?,?,?,?)",
                    (
                        name,
                        max(0.0, tokens - 1) if delay <= 1e-8 else tokens,
                        now,
                        blocked,
                        learned,
                    ),
                )
            return 0.0 if delay <= 1e-8 else delay

    def observe(self, endpoint, headers, delay=0):
        limit = headers.get("x-ratelimit-limit")
        try:
            learned = float(limit) if limit and float(limit) > 0 else None
        except ValueError:
            learned = None
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = self.now()
            for name in ("market_data", "market_data:" + endpoint):
                row = db.execute(
                    "SELECT tokens,updated,blocked_until,learned_rpm FROM buckets WHERE name=?",
                    (name,),
                ).fetchone()
                _, _, blocked, previous = row or (0.0, now, 0.0, None)
                bounded = min(previous, learned) if previous and learned else previous or learned
                db.execute(
                    "INSERT OR REPLACE INTO buckets VALUES (?,?,?,?,?)",
                    (name, 0.0, now, max(blocked, now + delay), bounded),
                )

    def read(self, key):
        with self.connect() as db:
            row = db.execute("SELECT payload,sha256 FROM pages WHERE key=?", (key,)).fetchone()
        if row is None:
            return None
        try:
            raw = zlib.decompress(row[0])
            if hashlib.sha256(raw).hexdigest() != row[1]:
                raise ValueError("checksum mismatch")
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise TypeError("not an object")
            return body
        except (TypeError, ValueError, zlib.error) as exc:
            raise CacheIntegrityError(
                "Historical page cache checksum/schema failed; explicit repair required"
            ) from exc

    def write(self, key, body):
        raw = json.dumps(body, sort_keys=True, allow_nan=False).encode()
        with self.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO pages VALUES (?,?,?,?)",
                (
                    key,
                    zlib.compress(raw),
                    hashlib.sha256(raw).hexdigest(),
                    datetime.now(UTC).isoformat(),
                ),
            )


def header_delay(headers, now, throttled=False):
    waits = [0.0]
    value = headers.get("retry-after")
    if value:
        try:
            waits.append(float(value))
        except ValueError:
            try:
                waits.append(parsedate_to_datetime(value).timestamp() - now)
            except (TypeError, ValueError, OverflowError):
                pass
    if headers.get("x-ratelimit-remaining") == "0" or value or throttled:
        try:
            waits.append(float(headers.get("x-ratelimit-reset", now)) - now)
        except ValueError:
            pass
    return max(waits)


class HistoricalRequestManager:
    """FIFO per event loop, shared SQLite throttling and file-locked deduplication.

    All networking is historical market-data GETs. Trading has an independent
    reservation namespace, but this manager never transmits brokerage requests.
    """

    def __init__(self, settings, client, store=None, sleep=asyncio.sleep, jitter=None):
        self.settings, self.client = settings, client
        self.store = store or HistoricalRequestStore(settings.nancy_historical_cache_dir)
        self.sleep = sleep
        self.jitter = jitter or (lambda: random.uniform(0, 1))
        self.queue = asyncio.Queue()
        self.pending = {}
        self.worker = None
        self.metrics = {"requests": 0, "cache_hits": 0, "retries": 0, "deduplicated": 0}

    async def get(self, url, *, params, headers, cache=True):
        parsed = httpx.URL(url)
        if str(parsed).split("?", 1)[0] != DATA_HOST + parsed.path or not (
            HISTORICAL_PATH.fullmatch(parsed.path)
            or parsed.path in {"/v1/corporate-actions", "/v1beta1/news"}
        ):
            raise ValueError("Only allowlisted historical Alpaca market-data GETs are permitted")
        # Never persist live/latest responses under an apparently historical key.
        try:
            end = datetime.fromisoformat(str(params["end"]))
            if end.tzinfo is None:
                if len(str(params["end"])) != 10:
                    raise ValueError("naive historical end")
                end = end.replace(tzinfo=UTC)
            if end >= datetime.now(UTC):
                raise ValueError("future historical end")
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(
                "Historical requests require a past, timezone-aware end (or date)"
            ) from exc
        identity = hashlib.sha256(str(headers.get("APCA-API-KEY-ID", "")).encode()).hexdigest()
        key = hashlib.sha256(
            json.dumps(
                [str(parsed), sorted((str(k), str(v)) for k, v in params.items()), identity],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        if key in self.pending:
            self.metrics["deduplicated"] += 1
            return await asyncio.shield(self.pending[key])
        future = asyncio.get_running_loop().create_future()
        future.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
        self.pending[key] = future
        await self.queue.put((key, url, dict(params), dict(headers), cache, future))
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(self._drain())
        return await asyncio.shield(future)

    async def _drain(self):
        while not self.queue.empty():
            key, url, params, headers, cache, future = await self.queue.get()
            try:
                result = await self._execute(key, url, params, headers, cache)
                future.set_result(result)
            except Exception as exc:  # noqa: BLE001 - deliver failures to every queued caller
                future.set_exception(exc)
            finally:
                self.pending.pop(key, None)
                self.queue.task_done()

    async def _wait(self, delay, deadline):
        if self.store.now() + delay > deadline:
            raise HistoricalRequestError(
                "Historical request wait budget exhausted; provider restriction respected"
            )
        await self.sleep(max(0.001, delay))

    @asynccontextmanager
    async def _slot(self, name, deadline):
        lock = FileLock(self.store.directory / "locks" / name, thread_local=False)
        while True:
            try:
                await asyncio.to_thread(lock.acquire, timeout=0)
                break
            except Timeout:
                await self._wait(0.1, deadline)
        try:
            yield
        finally:
            await asyncio.to_thread(lock.release)

    async def _attempt(self, endpoint, url, params, headers, attempt, deadline):
        # Couple admission and completion: delayed workers cannot send reserved slots in a burst.
        async with self._slot("market-data-network.lock", deadline):
            while True:
                delay = await asyncio.to_thread(
                    self.store.reserve,
                    endpoint,
                    self.settings.nancy_historical_data_rpm,
                    self.settings.nancy_historical_endpoint_rpm,
                )
                if not delay:
                    break
                await self._wait(delay, deadline)
            self.metrics["requests"] += 1
            try:
                response = await self.client.get(
                    url, params=params, headers=headers, follow_redirects=False
                )
            except httpx.TransportError:
                response = None
            wait = 0.0 if response is None else header_delay(response.headers, self.store.now(), response.status_code == 429)
            retryable = response is None or response.status_code in {429, 500, 502, 503, 504}
            if retryable:
                wait = max(wait, min(60.0, 2.0**attempt) + self.jitter())
            await asyncio.to_thread(
                self.store.observe, endpoint, response.headers if response is not None else {}, wait
            )
            return response, retryable, wait

    async def _execute(self, key, url, params, headers, cache):
        deadline = self.store.now() + self.settings.nancy_historical_max_wait_seconds
        async with self._slot(key + ".lock", deadline):
            body = await asyncio.to_thread(self.store.read, key) if cache else None
            if body is not None:
                self.metrics["cache_hits"] += 1
                return httpx.Response(
                    200, json=body, request=httpx.Request("GET", url, params=params)
                )
            endpoint = httpx.URL(url).path.rsplit("/", 1)[-1]
            for attempt in range(self.settings.nancy_historical_max_retries + 1):
                response, retryable, wait = await self._attempt(
                    endpoint, url, params, headers, attempt, deadline
                )
                if response is not None and response.status_code == 200:
                    body = response.json()
                    if not isinstance(body, dict):
                        raise HistoricalRequestError("Historical response schema is invalid")
                    if cache:
                        await asyncio.to_thread(self.store.write, key, body)
                    return response
                if not retryable or attempt == self.settings.nancy_historical_max_retries:
                    status = response.status_code if response is not None else "unavailable"
                    raise HistoricalRequestError(
                        f"Historical market-data HTTP {status}; retries exhausted or non-retryable; no demo fallback"
                    )
                self.metrics["retries"] += 1
                await self._wait(wait, deadline)
            raise AssertionError("unreachable retry state")

    async def close(self):
        if self.worker is not None:
            await asyncio.gather(self.worker, return_exceptions=True)
