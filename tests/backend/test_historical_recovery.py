import asyncio
import hashlib
import json
import multiprocessing
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from types import SimpleNamespace

import httpx
import pandas as pd
import pyarrow.parquet as pq
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.domain.monthly import MonthlyRequest, fingerprint
from app.services.alpha_profit_v4 import AlphaProfitV4Brain
from app.services.historical_ingestion import HistoricalDatasetIngestor, raw_record
from app.services.historical_requests import (
    DATA_HOST,
    CacheIntegrityError,
    HistoricalRequestError,
    HistoricalRequestManager,
    HistoricalRequestStore,
    header_delay,
    resolve_cache_directory,
)
from app.services.model_provenance import verify_model_bundle
from app.services.monthly_data import AlpacaHistoricalReader
from app.services.monthly_replay import MonthlyHistoricalReplay

START = datetime(2026, 9, 1, 13, 30, tzinfo=UTC)
END = START + timedelta(minutes=1)
PARAMS = {"start": START.isoformat(), "end": END.isoformat(), "feed": "sip"}
HEADERS = {"APCA-API-KEY-ID": "test-key", "APCA-API-SECRET-KEY": "test-secret"}
URL = DATA_HOST + "/v2/stocks/SPY/trades"


class Clock:
    def __init__(self):
        self.value = 1000.0

    def now(self):
        return self.value

    async def sleep(self, delay):
        self.value += delay
        await asyncio.sleep(0.001)


def config(tmp_path, **extra):
    return Settings(
        _env_file=None,
        nancy_historical_cache_dir=str(tmp_path),
        alpaca_paper_api_key=SecretStr("test-key"),
        alpaca_paper_secret_key=SecretStr("test-secret"),
        **extra,
    )


def process_budget_worker(directory, events, worker_id):
    async def run():
        def handler(request):
            events.put(time.time())
            return httpx.Response(200, json={"trades": []})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            settings = config(directory, nancy_historical_data_rpm=1200, nancy_historical_endpoint_rpm=1200)
            manager = HistoricalRequestManager(settings, client)
            for index in range(8):
                await manager.get(URL, params={**PARAMS, "job": worker_id, "page": index}, headers=HEADERS)
            await manager.close()
    asyncio.run(run())


def test_cross_process_dispatch_stress(tmp_path):
    context = multiprocessing.get_context("spawn")
    events = context.Queue()
    workers = [context.Process(target=process_budget_worker, args=(str(tmp_path), events, index)) for index in range(4)]
    try:
        for worker in workers:
            worker.start()
        timestamps = sorted(events.get(timeout=20) for _ in range(32))
        for worker in workers:
            worker.join(timeout=20)
            assert worker.exitcode == 0
        assert all(b - a >= .05 - .002 for a, b in pairwise(timestamps))
        assert max(sum(at <= other < at + .25 - .002 for other in timestamps) for at in timestamps) <= 5
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
            worker.join(timeout=5)
        events.close()


@pytest.mark.asyncio
async def test_shared_budget_concurrency_stress(tmp_path):
    clock, timestamps = Clock(), []

    def handler(request):
        timestamps.append(clock.now())
        return httpx.Response(200, json={"trades": [], "next_page_token": None})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        managers = [
            HistoricalRequestManager(
                config(
                    tmp_path,
                    nancy_historical_data_rpm=20,
                    nancy_historical_endpoint_rpm=20,
                ),
                client,
                HistoricalRequestStore(tmp_path, clock.now),
                clock.sleep,
                lambda: 0,
            )
            for _ in range(4)
        ]
        await asyncio.gather(
            *(
                managers[i % 4].get(
                    URL, params={**PARAMS, "request_id": i}, headers=HEADERS
                )
                for i in range(80)
            )
        )
        for manager in managers:
            await manager.close()
    assert len(timestamps) == 80
    times = sorted(timestamps)
    assert all(b - a >= 3 - 1e-6 for a, b in pairwise(times))
    assert max(sum(at <= other < at + 60 for other in times) for at in times) <= 20
    assert times[-1] - times[0] >= 237 - 1e-6


@pytest.mark.asyncio
async def test_queue_deduplicates_and_cache_survives_new_manager(tmp_path):
    calls = []
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: (calls.append(r), httpx.Response(200, json={"trades": []}))[1]
        )
    ) as client:
        manager = HistoricalRequestManager(config(tmp_path), client)
        results = await asyncio.gather(
            *(manager.get(URL, params=PARAMS, headers=HEADERS) for _ in range(20))
        )
        await manager.close()
        another = HistoricalRequestManager(config(tmp_path), client)
        assert (
            await another.get(URL, params=PARAMS, headers=HEADERS)
        ).json() == results[0].json()
        await another.close()
    assert len(calls) == 1
    assert manager.metrics["deduplicated"] == 19
    assert another.metrics["cache_hits"] == 1
    assert b"test-secret" not in (tmp_path / "requests.sqlite3").read_bytes()


@pytest.mark.asyncio
async def test_cache_corruption_fails_closed(tmp_path):
    calls = []
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: (calls.append(r), httpx.Response(200, json={"trades": []}))[1]
        )
    ) as client:
        manager = HistoricalRequestManager(config(tmp_path), client)
        await manager.get(URL, params=PARAMS, headers=HEADERS)
        with sqlite3.connect(tmp_path / "requests.sqlite3") as db:
            db.execute("UPDATE pages SET payload=?", (b"corrupt",))
        with pytest.raises(CacheIntegrityError):
            await manager.get(URL, params=PARAMS, headers=HEADERS)
        await manager.close()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_429_retry_after_and_reset_are_respected(tmp_path):
    clock, times = Clock(), []

    def handler(request):
        times.append(clock.now())
        if len(times) == 1:
            return httpx.Response(
                429,
                headers={
                    "Retry-After": "5",
                    "X-RateLimit-Reset": "1007",
                    "X-RateLimit-Remaining": "0",
                },
            )
        return httpx.Response(200, json={"trades": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        manager = HistoricalRequestManager(
            config(tmp_path),
            client,
            HistoricalRequestStore(tmp_path, clock.now),
            clock.sleep,
            lambda: 0,
        )
        await manager.get(URL, params=PARAMS, headers=HEADERS)
        await manager.close()
    assert times == [1000, 1007]
    assert manager.metrics["retries"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status,attempts", [(403, 1), (401, 1), (429, 3), (503, 3)])
async def test_bounded_retries_and_authentication_not_retried(
    tmp_path, status, attempts
):
    clock, calls = Clock(), []
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: (calls.append(r), httpx.Response(status))[1]
        )
    ) as client:
        manager = HistoricalRequestManager(
            config(tmp_path, nancy_historical_max_retries=2),
            client,
            HistoricalRequestStore(tmp_path, clock.now),
            clock.sleep,
            lambda: 0,
        )
        with pytest.raises(HistoricalRequestError, match=f"HTTP {status}"):
            await manager.get(URL, params=PARAMS, headers=HEADERS)
        await manager.close()
    assert len(calls) == attempts


@pytest.mark.asyncio
async def test_long_provider_wait_fails_without_retrying_early(tmp_path):
    clock, calls = Clock(), []
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: (
                calls.append(r),
                httpx.Response(429, headers={"Retry-After": "1000"}),
            )[1]
        )
    ) as client:
        manager = HistoricalRequestManager(
            config(tmp_path, nancy_historical_max_wait_seconds=30),
            client,
            HistoricalRequestStore(tmp_path, clock.now),
            clock.sleep,
        )
        with pytest.raises(HistoricalRequestError, match="wait budget"):
            await manager.get(URL, params=PARAMS, headers=HEADERS)
        await manager.close()
    assert len(calls) == 1


def test_response_headers_lower_budget_and_keep_trading_separate(tmp_path):
    clock = Clock()
    store = HistoricalRequestStore(tmp_path, clock.now)
    assert store.reserve("bars", 120, 60) == 0
    store.observe("bars", httpx.Headers({"X-RateLimit-Limit": "10"}))
    assert store.reserve("quotes", 120, 60) == 6
    assert store.reserve("account", 20, 20, domain="trading") == 0
    assert (
        header_delay(
            httpx.Headers({"Retry-After": "Thu, 01 Jan 1970 00:16:45 GMT"}), 1000
        )
        == 5
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "https://api.alpaca.markets/v2/orders",
        "https://paper-api.alpaca.markets/v2/orders",
        "https://example.com/v2/stocks/SPY/trades",
    ],
)
async def test_manager_cannot_reach_any_order_api(tmp_path, url):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: pytest.fail("No network allowed"))
    ) as client:
        manager = HistoricalRequestManager(config(tmp_path), client)
        with pytest.raises(ValueError, match="allowlisted"):
            await manager.get(url, params=PARAMS, headers=HEADERS)


@pytest.mark.asyncio
async def test_parquet_checkpoint_resume_and_nanosecond_accuracy(tmp_path):
    calls, fail = [], True

    def handler(request):
        nonlocal fail
        token = request.url.params.get("page_token")
        calls.append(token)
        if token and fail:
            fail = False
            return httpx.Response(503)
        row = {
            "t": "2026-09-01T13:30:00.001530016Z"
            if token is None
            else "2026-09-01T13:30:01.000000001Z",
            "p": 500,
            "s": 100,
        }
        return httpx.Response(
            200,
            json={
                "trades": [row],
                "next_page_token": "second" if token is None else None,
            },
        )

    clock = Clock()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        settings = config(tmp_path / "cache", nancy_historical_max_retries=0)
        manager = HistoricalRequestManager(
            settings,
            client,
            HistoricalRequestStore(tmp_path / "cache", clock.now),
            clock.sleep,
        )
        reader = AlpacaHistoricalReader(settings, client, manager)
        ingest = HistoricalDatasetIngestor(reader, tmp_path / "datasets")
        with pytest.raises(HistoricalRequestError):
            await ingest.download("SPY", "trades", START, END)
        query = ingest.query("SPY", "trades", START, END, "sip")
        checkpoint = ingest.inspect(query)
        assert (
            checkpoint["record_count"] == 1
            and checkpoint["next_page_token"] == "second"
        )
        report = await ingest.download("SPY", "trades", START, END)
        assert report["status"] == "DOWNLOAD_COMPLETE" and report["record_count"] == 2
        assert calls == [None, "second", "second"]
        page = pq.read_table(
            ingest.location(query) / report["parts"][0]["path"]
        ).to_pylist()
        assert (
            page[0]["timestamp_ns"]
            == pd.Timestamp("2026-09-01T13:30:00.001530016Z").value
        )
        before = len(calls)
        assert (await ingest.download("SPY", "trades", START, END))[
            "dataset_sha256"
        ] == report["dataset_sha256"]
        assert len(calls) == before
        path = ingest.location(query) / report["parts"][0]["path"]
        path.write_bytes(path.read_bytes() + b"corrupt")
        with pytest.raises(CacheIntegrityError):
            ingest.inspect(query)
        await manager.close()


@pytest.mark.asyncio
async def test_repeated_pagination_never_becomes_complete(tmp_path):
    clock = Clock()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(
                200,
                json={
                    "trades": [{"t": START.isoformat(), "p": 500, "s": 100}],
                    "next_page_token": "again",
                },
            )
        )
    ) as client:
        settings = config(tmp_path / "cache")
        manager = HistoricalRequestManager(
            settings,
            client,
            HistoricalRequestStore(tmp_path / "cache", clock.now),
            clock.sleep,
        )
        ingest = HistoricalDatasetIngestor(
            AlpacaHistoricalReader(settings, client, manager), tmp_path / "datasets"
        )
        with pytest.raises(ValueError, match="Repeated"):
            await ingest.download("SPY", "trades", START, END)
        assert (
            ingest.inspect(ingest.query("SPY", "trades", START, END, "sip"))["status"]
            == "DOWNLOADING"
        )
        await manager.close()


@pytest.mark.parametrize("stamp", ["2026-09-01T13:30:00", "2026-09-01T13:31:01Z", None])
def test_bad_historical_timestamps_fail_closed(stamp):
    with pytest.raises(ValueError):
        raw_record("SPY", "trades", {"t": stamp}, START, END)


def test_nanoseconds_never_round_availability_backwards():
    event = AlpacaHistoricalReader.event(
        "SPY", "trades", {"t": "2026-09-01T13:30:00.001530016Z", "p": 500, "s": 100}
    )
    assert (
        pd.Timestamp(event.available_at).value
        >= pd.Timestamp("2026-09-01T13:30:00.001530016Z").value
    )


def test_429_reset_is_respected_even_without_remaining_header():
    assert header_delay(httpx.Headers({"X-RateLimit-Reset": "1010"}), 1000, throttled=True) == 10


def test_shared_cache_location_does_not_depend_on_launch_directory(tmp_path, monkeypatch):
    expected = resolve_cache_directory("historical-cache")
    monkeypatch.chdir(tmp_path)
    assert resolve_cache_directory("historical-cache") == expected
    assert resolve_cache_directory(tmp_path) == tmp_path.resolve()


def test_dataset_checksum_is_content_based_not_download_time():
    from app.services.historical_ingestion import dataset_digest

    a = [{"sha256": "a" * 64, "downloaded_at": "2026-10-01T00:00:00Z"}]
    b = [{"sha256": "a" * 64, "downloaded_at": "2026-10-12T00:00:00Z"}]
    assert dataset_digest(a) == dataset_digest(b)


def test_model_provenance_requires_independent_anchor(tmp_path):
    artifact = tmp_path / "evidence.json"
    evidence = {"setup_stats": {"momentum": {"sample_size": 50}}}
    artifact.write_text(json.dumps(evidence))
    sha = hashlib.sha256(artifact.read_bytes()).hexdigest()
    bundle = {
        "artifact_sha256": sha,
        "git_sha": "a" * 40,
        "created_at": "2026-08-31T12:00:00Z",
        "available_at": "2026-08-31T12:01:00Z",
        "training_cutoff": "2026-08-28T20:00:00Z",
        "strategy_version": "alpha-profit-v4",
        "feature_transform_sha256": "b" * 64,
        "scoring_weights": {"momentum": 1},
        "risk_settings": {"risk_per_trade": 0.005},
        "training_datasets": [
            {
                "identity": "licensed-past-bars",
                "sha256": "c" * 64,
                "available_through": "2026-08-28T20:00:00Z",
            }
        ],
    }
    assert not verify_model_bundle(bundle, artifact, START, fingerprint(evidence), {})[
        "verified"
    ]
    anchor = {
        sha: {
            "git_sha": bundle["git_sha"],
            "created_at": "2026-08-31T12:02:00Z",
            "artifact_sha256": sha,
            "manifest_sha256": fingerprint(bundle),
        }
    }
    assert verify_model_bundle(bundle, artifact, START, fingerprint(evidence), anchor)[
        "verified"
    ]
    future = {**bundle, "training_cutoff": "2026-10-01T00:00:00Z"}
    assert not verify_model_bundle(
        future, artifact, START, fingerprint(evidence), anchor
    )["verified"]
    assert not verify_model_bundle(bundle, artifact, START, "d" * 64, anchor)[
        "verified"
    ]


@pytest.mark.asyncio
async def test_retrospective_label_does_not_bypass_missing_data_or_risk(tmp_path):
    settings = Settings(_env_file=None, nancy_monthly_archive_dir=str(tmp_path))
    runtime = SimpleNamespace(
        settings=settings, alpha=AlphaProfitV4Brain(settings), market_data=None
    )
    replay = MonthlyHistoricalReplay(runtime)
    historical = await replay.preflight(MonthlyRequest())
    retrospective = await replay.preflight(
        MonthlyRequest(validation_category="RETROSPECTIVE")
    )
    assert not historical["ready"] and not retrospective["ready"]
    assert "RETROSPECTIVE" == retrospective["freeze"]["validation_category"]
    assert (
        retrospective["freeze"]["model_provenance"]["historically_out_of_sample"]
        is False
    )
    assert any("archive" in reason for reason in retrospective["blockers"])
    assert (
        retrospective["freeze"]["settings_hash"]
        == historical["freeze"]["settings_hash"]
    )
    assert retrospective["freeze"]["daily_entry_cap"] == 4


def test_calendar_and_missing_coverage_inventory(tmp_path):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts" / "historical_recovery.py"
    spec = importlib.util.spec_from_file_location("recovery_cli", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sessions = module.session_plan(Settings(_env_file=None), "2026-09")
    assert len(sessions) == 41
    assert sessions[0]["date"] == "2026-08-04"
    assert sum(day["warmup"] for day in sessions) == 20
    assert all(day["date"] != "2026-09-07" for day in sessions)
    reader = AlpacaHistoricalReader(Settings(_env_file=None))
    ingest = HistoricalDatasetIngestor(reader, tmp_path)
    assert (
        ingest.inspect(ingest.query("SPY", "quotes", START, END, "sip"))["status"]
        == "MISSING"
    )
