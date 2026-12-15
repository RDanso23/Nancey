"""Archive authenticated Alpaca market observations without submitting any orders.

This is observation collection, not evidence that the strategy is profitable. Closed,
historical and stale observations remain labeled and are never counted as fresh.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

DEFAULT_SYMBOLS = (
    "AAPL",
    "AMD",
    "AVGO",
    "META",
    "MSFT",
    "NVDA",
    "QQQ",
    "SMCI",
    "SPY",
    "TSLA",
)
SNAPSHOTS_URL = "https://data.alpaca.markets/v2/stocks/snapshots"
CLOCK_URL = "https://paper-api.alpaca.markets/v2/clock"
COMPONENTS = {
    "latestQuote": 30,
    "latestTrade": 30,
    "minuteBar": 180,
    "dailyBar": None,
    "prevDailyBar": None,
}


@dataclass(frozen=True)
class Credentials:
    key: str = field(repr=False)
    secret: str = field(repr=False)

    @classmethod
    def from_env(cls) -> Credentials | None:
        key = os.environ.get("ALPACA_PAPER_API_KEY", "").strip()
        secret = os.environ.get("ALPACA_PAPER_SECRET_KEY", "").strip()
        return cls(key, secret) if key and secret else None

    def headers(self) -> dict[str, str]:
        return {"APCA-API-KEY-ID": self.key, "APCA-API-SECRET-KEY": self.secret}


@dataclass(frozen=True)
class CollectionConfig:
    output_dir: Path
    duration_seconds: float = 120
    interval_seconds: float = 15
    symbols: tuple[str, ...] = DEFAULT_SYMBOLS
    feed: str = "iex"

    def __post_init__(self) -> None:
        if (
            not math.isfinite(self.duration_seconds)
            or not 0 <= self.duration_seconds <= 86400
        ):
            raise ValueError("duration-seconds must be between 0 and 86400")
        if (
            not math.isfinite(self.interval_seconds)
            or not 1 <= self.interval_seconds <= 3600
        ):
            raise ValueError("interval-seconds must be between 1 and 3600")
        if not 1 <= len(self.symbols) <= 50 or len(set(self.symbols)) != len(
            self.symbols
        ):
            raise ValueError("Select 1–50 unique symbols")
        if any(
            not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}", symbol)
            for symbol in self.symbols
        ):
            raise ValueError("Invalid stock symbol")
        if self.feed not in {"iex", "sip", "delayed_sip"}:
            raise ValueError("Unsupported Alpaca equities feed")


def utc_now() -> datetime:
    return datetime.now(UTC)


def parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value or len(value) > 80:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def valid_component(kind: str, raw: dict[str, Any]) -> bool:
    def number(field, *, positive=False, integer=False):
        value = raw.get(field)
        return (
            type(value) in {int, float}
            and math.isfinite(value)
            and (value > 0 if positive else value >= 0)
            and (not integer or value % 1 == 0)
        )

    if kind == "latestQuote":
        return (
            number("bp", positive=True)
            and number("ap", positive=True)
            and raw["ap"] >= raw["bp"]
        )
    if kind == "latestTrade":
        return number("p", positive=True) and number("s", integer=True)
    if kind in {"minuteBar", "dailyBar", "prevDailyBar"}:
        return (
            all(number(field, positive=True) for field in ("o", "h", "l", "c"))
            and number("v", integer=True)
            and raw["l"] <= raw["o"] <= raw["h"]
            and raw["l"] <= raw["c"] <= raw["h"]
        )
    return False


def redact(value: Any, credentials: Credentials | None) -> Any:
    """Keep broker secrets out of artifacts, including unexpectedly echoed JSON."""
    if isinstance(value, dict):
        return {
            redact(key, credentials): "[REDACTED]"
            if any(
                token in key.lower()
                for token in ("secret", "api_key", "api-key", "authorization")
            )
            else redact(item, credentials)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item, credentials) for item in value]
    if isinstance(value, str) and credentials:
        for secret in (credentials.key, credentials.secret):
            if secret:
                value = value.replace(secret, "[REDACTED]")
    return value


class ObservationStore:
    def __init__(self, path: Path):
        self.connection = sqlite3.connect(path)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS real_market_observations (
                id TEXT PRIMARY KEY,
                provider TEXT NOT NULL,
                feed TEXT NOT NULL,
                symbol TEXT NOT NULL,
                kind TEXT NOT NULL,
                source_timestamp TEXT NOT NULL,
                received_at TEXT NOT NULL,
                age_seconds REAL NOT NULL,
                market_status TEXT NOT NULL,
                status TEXT NOT NULL,
                fresh INTEGER NOT NULL,
                stale INTEGER NOT NULL,
                raw_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS real_market_observations_time
                ON real_market_observations(source_timestamp);
            CREATE TEMP TABLE current_run_observations (
                id TEXT PRIMARY KEY, fresh INTEGER NOT NULL, stale INTEGER NOT NULL
            );
        """)

    def add(
        self, *, feed, symbol, kind, raw, source_at, received_at, market_open
    ) -> bool:
        payload = json.dumps(
            raw, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        identity = json.dumps(["alpaca", feed, symbol, kind, iso(source_at), payload])
        observation_id = hashlib.sha256(identity.encode()).hexdigest()
        age = max(0.0, (received_at - source_at).total_seconds())
        threshold = COMPONENTS[kind]
        stale = threshold is not None and age > threshold
        historical = threshold is None or feed == "delayed_sip"
        fresh = market_open is True and not stale and not historical
        market_status = (
            "open"
            if market_open is True
            else "closed"
            if market_open is False
            else "unknown"
        )
        status = (
            "market_closed"
            if market_open is False
            else "unknown_market_clock"
            if market_open is None
            else "historical"
            if historical
            else "stale"
            if stale
            else "fresh"
        )
        cursor = self.connection.execute(
            """INSERT OR IGNORE INTO real_market_observations
               VALUES (?, 'alpaca', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                observation_id,
                feed,
                symbol,
                kind,
                iso(source_at),
                iso(received_at),
                age,
                market_status,
                status,
                int(fresh),
                int(stale),
                payload,
            ),
        )
        inserted = cursor.rowcount == 1
        self.connection.execute(
            """INSERT INTO current_run_observations VALUES (?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET fresh=max(fresh,excluded.fresh),
                   stale=max(stale,excluded.stale)""",
            (observation_id, int(fresh), int(stale)),
        )
        return inserted

    def summary(self) -> dict[str, Any]:
        self.connection.commit()
        row = self.connection.execute(
            """SELECT count(*), coalesce(sum(fresh),0), coalesce(sum(stale),0),
               min(source_timestamp), max(source_timestamp) FROM real_market_observations"""
        ).fetchone()
        by_status = dict(
            self.connection.execute(
                "SELECT status, count(*) FROM real_market_observations GROUP BY status"
            ).fetchall()
        )
        return {
            "observations": row[0],
            "fresh_observations": row[1],
            "stale_observations": row[2],
            "first_source_timestamp": row[3],
            "last_source_timestamp": row[4],
            "by_status": by_status,
        }

    def run_summary(self) -> dict[str, Any]:
        row = self.connection.execute(
            """SELECT count(*), coalesce(sum(r.fresh),0), coalesce(sum(r.stale),0),
               min(o.source_timestamp),max(o.source_timestamp)
               FROM current_run_observations r JOIN real_market_observations o ON r.id=o.id"""
        ).fetchone()
        return {
            "run_observation_count": row[0],
            "fresh_count": row[1],
            "stale_count": row[2],
            "first_source_timestamp": row[3],
            "last_source_timestamp": row[4],
        }

    def close(self) -> None:
        self.connection.commit()
        self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.connection.close()


async def request_json(client, url, *, params, credentials, errors, sleep):
    for attempt in range(3):
        try:
            response = await client.get(
                url,
                params=params,
                headers=credentials.headers(),
                timeout=10,
                follow_redirects=False,
            )
            status = response.status_code
            if status in {401, 403}:
                errors[f"http_{status}"] += 1
                return None, True
            if status == 429 or status >= 500:
                errors[f"http_{status}"] += 1
            elif status != 200:
                errors[f"http_{status}"] += 1
                return None, False
            else:
                payload = response.json()
                if isinstance(payload, dict):
                    json.dumps(payload, allow_nan=False)
                    return payload, False
                errors["invalid_response_shape"] += 1
                return None, False
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            # Exception text/response bodies may echo headers. Store only class names.
            errors[type(exc).__name__] += 1
        if attempt < 2:
            await sleep(min(2**attempt, 4))
    return None, False


async def collect_experience(
    config: CollectionConfig,
    *,
    client=None,
    credentials: Credentials | None = None,
    now: Callable[[], datetime] = utc_now,
    monotonic: Callable[[], float] = time.monotonic,
    sleep=asyncio.sleep,
) -> dict[str, Any]:
    """Collect a bounded run; injected services make authentication/failure tests offline."""
    credentials = credentials or Credentials.from_env()
    config.output_dir.mkdir(parents=True, exist_ok=True)
    errors: Counter[str] = Counter()
    unknown_symbols: set[str] = set()
    store = ObservationStore(config.output_dir / "real-market-experience.sqlite3")
    started_at = iso(now())
    run = {
        "cycles": 0,
        "timestamped_observations_seen": 0,
        "new_observations": 0,
        "duplicate_observations": 0,
        "invalid_timestamps": 0,
        "invalid_payloads": 0,
        "authenticated_snapshot_responses": 0,
    }
    clock_payload = None
    last_market_open = None
    summary: dict[str, Any] = {}

    def checkpoint(status, exit_code=None):
        nonlocal summary
        summary = {
            "schema_version": 1,
            "status": status,
            "provider": "alpaca",
            "feed": config.feed,
            "symbols": list(config.symbols),
            "started_at": started_at,
            "updated_at": iso(now()),
            "run": dict(run),
            "database": store.summary(),
            "unknown_symbols": sorted(unknown_symbols),
            "errors": dict(errors),
            "last_market_clock": redact(clock_payload, credentials),
            "market_open": last_market_open,
            "new_count": run["new_observations"],
            "error_count": sum(errors.values())
            + run["invalid_timestamps"]
            + run["invalid_payloads"],
            **store.run_summary(),
            "orders_submitted": 0,
            "data_policy": "Authenticated source observations only; no demo substitution. "
            "Closed, stale and historical records are not fresh. "
            "Collection does not prove a profitable trading strategy.",
        }
        if exit_code is not None:
            summary["exit_code"] = exit_code
        temporary = config.output_dir / "real-market-experience-summary.json.tmp"
        temporary.write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
        temporary.replace(config.output_dir / "real-market-experience-summary.json")

    async def collect(active_client):
        nonlocal clock_payload, last_market_open
        deadline = monotonic() + config.duration_seconds
        while True:
            run["cycles"] += 1
            clock_payload, clock_auth_failed = await request_json(
                active_client,
                CLOCK_URL,
                params=None,
                credentials=credentials,
                errors=errors,
                sleep=sleep,
            )
            market_open = None
            if clock_payload is not None:
                clock_at = parse_timestamp(clock_payload.get("timestamp"))
                if (
                    type(clock_payload.get("is_open")) is bool
                    and clock_at is not None
                    and abs((now() - clock_at).total_seconds()) <= 30
                ):
                    market_open = clock_payload["is_open"]
                else:
                    errors["invalid_market_clock"] += 1
            last_market_open = market_open
            snapshots, data_auth_failed = await request_json(
                active_client,
                SNAPSHOTS_URL,
                params={"symbols": ",".join(config.symbols), "feed": config.feed},
                credentials=credentials,
                errors=errors,
                sleep=sleep,
            )
            if snapshots is not None:
                run["authenticated_snapshot_responses"] += 1
                for symbol in config.symbols:
                    snapshot = snapshots.get(symbol)
                    if not isinstance(snapshot, dict):
                        unknown_symbols.add(symbol)
                        continue
                    unknown_symbols.discard(symbol)
                    received_at = now()
                    for kind in COMPONENTS:
                        raw = snapshot.get(kind)
                        if raw is None:
                            continue
                        if not isinstance(raw, dict):
                            run["invalid_payloads"] += 1
                            continue
                        source_at = parse_timestamp(raw.get("t"))
                        if source_at is None or source_at > received_at + timedelta(
                            seconds=5
                        ):
                            run["invalid_timestamps"] += 1
                            continue
                        if not valid_component(kind, raw):
                            run["invalid_payloads"] += 1
                            continue
                        safe_raw = redact(raw, credentials)
                        try:
                            inserted = store.add(
                                feed=config.feed,
                                symbol=symbol,
                                kind=kind,
                                raw=safe_raw,
                                source_at=source_at,
                                received_at=received_at,
                                market_open=market_open,
                            )
                        except (ValueError, TypeError):
                            run["invalid_payloads"] += 1
                            continue
                        run["timestamped_observations_seen"] += 1
                        run[
                            "new_observations" if inserted else "duplicate_observations"
                        ] += 1
            checkpoint("collecting")
            if clock_auth_failed or data_auth_failed:
                errors["authentication_failed"] += 1
                break
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            await sleep(min(config.interval_seconds, remaining))

    try:
        if credentials is None:
            errors["paper_credentials_missing"] += 1
        elif client is not None:
            await collect(client)
        else:
            async with httpx.AsyncClient() as active_client:
                await collect(active_client)
        successful = run["timestamped_observations_seen"] > 0 and not errors.get(
            "authentication_failed"
        )
        checkpoint(
            "completed" if successful else "failed_no_authentic_data",
            0 if successful else 2,
        )
        return summary
    finally:
        store.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration-seconds", type=float, default=120)
    parser.add_argument("--interval-seconds", type=float, default=15)
    parser.add_argument("--output-dir", type=Path, default=Path("paper-artifacts"))
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    parser.add_argument("--feed", default="iex", choices=("iex", "sip", "delayed_sip"))
    args = parser.parse_args()
    try:
        config = CollectionConfig(
            output_dir=args.output_dir,
            duration_seconds=args.duration_seconds,
            interval_seconds=args.interval_seconds,
            symbols=tuple(
                dict.fromkeys(
                    part.strip().upper()
                    for part in args.symbols.split(",")
                    if part.strip()
                )
            ),
            feed=args.feed,
        )
    except ValueError as exc:
        parser.error(str(exc))
    result = asyncio.run(collect_experience(config))
    print(
        json.dumps(
            {
                key: result[key]
                for key in ("status", "provider", "feed", "run", "database", "errors")
            }
        )
    )
    return result["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
