"""The collector archives source evidence and cannot submit broker orders."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "collect_real_market_experience.py"
)
SPEC = importlib.util.spec_from_file_location(
    "real_market_experience_collector", SCRIPT
)
collector = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = collector
SPEC.loader.exec_module(collector)

NOW = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
CREDENTIALS = collector.Credentials("paper-key-private-123", "paper-secret-private-456")


class FakeClock:
    def __init__(self):
        self.elapsed = 0.0
        self.sleeps = []

    def now(self):
        return NOW + timedelta(seconds=self.elapsed)

    def monotonic(self):
        return self.elapsed

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.elapsed += seconds


class FakeClient:
    def __init__(
        self, snapshots=None, *, is_open=True, clock_status=200, data_status=200
    ):
        self.clock = FakeClock()
        self.snapshots = snapshots if snapshots is not None else snapshot()
        self.is_open = is_open
        self.clock_status = clock_status
        self.data_status = data_status
        self.calls = []
        self.failures_left = 0
        self.clock_payload = None

    async def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        assert url in {collector.CLOCK_URL, collector.SNAPSHOTS_URL}
        assert kwargs["timeout"] == 10
        assert kwargs["follow_redirects"] is False
        assert kwargs["headers"] == CREDENTIALS.headers()
        request = httpx.Request("GET", url)
        if self.failures_left > 0:
            self.failures_left -= 1
            raise httpx.ConnectError(
                f"unexpected secret echo {CREDENTIALS.secret}", request=request
            )
        if url == collector.CLOCK_URL:
            payload = self.clock_payload or {
                "timestamp": self.clock.now().isoformat(),
                "is_open": self.is_open,
                "next_open": "2026-12-15T09:30:00-05:00",
                "next_close": "2026-12-14T16:00:00-05:00",
            }
            return httpx.Response(self.clock_status, json=payload, request=request)
        return httpx.Response(self.data_status, json=self.snapshots, request=request)


def snapshot(timestamp=None):
    return {
        "SPY": {
            "latestTrade": {"t": (timestamp or NOW).isoformat(), "p": 601.25, "s": 100},
            "latestQuote": {
                "t": (timestamp or NOW).isoformat(),
                "bp": 601.2,
                "ap": 601.3,
            },
            "minuteBar": {
                "t": (timestamp or NOW).isoformat(),
                "o": 601,
                "h": 602,
                "l": 600.5,
                "c": 601.25,
                "v": 3000,
            },
        }
    }


async def run(tmp_path, client, **kwargs):
    config = collector.CollectionConfig(
        output_dir=tmp_path,
        duration_seconds=kwargs.pop("duration_seconds", 0),
        interval_seconds=kwargs.pop("interval_seconds", 1),
        symbols=("SPY",),
        **kwargs,
    )
    return await collector.collect_experience(
        config,
        client=client,
        credentials=CREDENTIALS,
        now=client.clock.now,
        monotonic=client.clock.monotonic,
        sleep=client.clock.sleep,
    )


def rows(tmp_path):
    with sqlite3.connect(tmp_path / "real-market-experience.sqlite3") as connection:
        connection.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in connection.execute("SELECT * FROM real_market_observations")
        ]


def assert_no_secrets(tmp_path):
    for path in tmp_path.iterdir():
        if path.is_file():
            content = path.read_bytes()
            assert CREDENTIALS.key.encode() not in content
            assert CREDENTIALS.secret.encode() not in content


@pytest.mark.asyncio
async def test_authenticated_read_only_collection_records_real_payload_and_provenance(
    tmp_path,
):
    client = FakeClient()
    result = await run(tmp_path, client)
    assert result["exit_code"] == 0
    assert result["provider"] == "alpaca"
    assert result["feed"] == "iex"
    assert result["market_open"] is True
    assert (
        result["run_observation_count"]
        == result["new_count"]
        == result["fresh_count"]
        == 3
    )
    assert result["last_source_timestamp"] == NOW.isoformat()
    assert result["orders_submitted"] == 0
    assert len(client.calls) == 2
    assert client.calls[1][1]["params"] == {"symbols": "SPY", "feed": "iex"}
    saved = rows(tmp_path)
    assert {row["kind"] for row in saved} == {"latestTrade", "latestQuote", "minuteBar"}
    assert all(
        row["provider"] == "alpaca" and row["status"] == "fresh" for row in saved
    )
    trade = next(row for row in saved if row["kind"] == "latestTrade")
    assert json.loads(trade["raw_json"]) == client.snapshots["SPY"]["latestTrade"]
    assert (
        json.loads((tmp_path / "real-market-experience-summary.json").read_text())
        == result
    )
    assert_no_secrets(tmp_path)


@pytest.mark.asyncio
async def test_no_credentials_never_contacts_provider_or_substitutes_demo(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("ALPACA_PAPER_API_KEY", raising=False)
    monkeypatch.delenv("ALPACA_PAPER_SECRET_KEY", raising=False)
    client = FakeClient()
    result = await collector.collect_experience(
        collector.CollectionConfig(tmp_path, duration_seconds=0),
        client=client,
    )
    assert result["exit_code"] != 0
    assert result["run_observation_count"] == 0
    assert result["errors"] == {"paper_credentials_missing": 1}
    assert client.calls == []
    assert rows(tmp_path) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_failed_authentication_is_nonzero_without_retry_or_fake_records(
    tmp_path, status
):
    client = FakeClient(clock_status=status, data_status=status)
    result = await run(tmp_path, client)
    assert result["exit_code"] != 0
    assert result["fresh_count"] == result["run_observation_count"] == 0
    assert result["errors"]["authentication_failed"] == 1
    assert len(client.calls) == 2
    assert client.clock.sleeps == []
    assert rows(tmp_path) == []
    assert_no_secrets(tmp_path)


@pytest.mark.asyncio
async def test_repeated_snapshots_are_not_new_experience_and_restart_retains_evidence(
    tmp_path,
):
    client = FakeClient()
    result = await run(tmp_path, client, duration_seconds=3)
    assert result["run"]["timestamped_observations_seen"] > 3
    assert result["run_observation_count"] == result["new_count"] == 3
    assert result["database"]["observations"] == 3
    assert result["run"]["duplicate_observations"] > 0
    restarted = await run(tmp_path, FakeClient())
    assert (
        restarted["exit_code"] == 0
    )  # Real responses, even though no new unique rows.
    assert restarted["new_count"] == 0
    assert restarted["run_observation_count"] == restarted["fresh_count"] == 3
    assert restarted["database"]["observations"] == len(rows(tmp_path)) == 3


@pytest.mark.asyncio
async def test_historical_database_alone_cannot_pass_new_run_authentication(tmp_path):
    await run(tmp_path, FakeClient())
    result = await run(tmp_path, FakeClient(snapshots={}))
    assert result["exit_code"] != 0
    assert result["database"]["observations"] == 3
    assert result["run_observation_count"] == result["fresh_count"] == 0
    assert result["unknown_symbols"] == ["SPY"]


@pytest.mark.asyncio
async def test_closed_market_records_do_not_become_fresh_even_with_recent_timestamps(
    tmp_path,
):
    result = await run(tmp_path, FakeClient(is_open=False))
    assert result["exit_code"] == 0
    assert result["market_open"] is False
    assert result["fresh_count"] == 0
    assert result["database"]["by_status"] == {"market_closed": 3}
    assert all(row["fresh"] == 0 for row in rows(tmp_path))


@pytest.mark.asyncio
async def test_source_age_not_receive_time_controls_staleness(tmp_path):
    client = FakeClient(snapshot(NOW - timedelta(minutes=10)))
    result = await run(tmp_path, client)
    assert result["exit_code"] == 0
    assert result["fresh_count"] == 0
    assert result["stale_count"] == 3
    assert result["database"]["by_status"] == {"stale": 3}
    assert all(row["age_seconds"] == 600 for row in rows(tmp_path))
    assert all(row["received_at"] != row["source_timestamp"] for row in rows(tmp_path))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "timestamp", [None, "", "bad", "2026-12-14T15:00:00", "2026-12-15T15:00:00Z"]
)
async def test_missing_invalid_naive_and_future_timestamps_fail_closed(
    tmp_path, timestamp
):
    raw = {"SPY": {"latestTrade": {"p": 601.25, "t": timestamp}}}
    result = await run(tmp_path, FakeClient(raw))
    assert result["exit_code"] != 0
    assert result["run"]["invalid_timestamps"] == 1
    assert result["run_observation_count"] == 0
    assert rows(tmp_path) == []


@pytest.mark.asyncio
async def test_daily_and_delayed_feed_cannot_inflate_fresh_live_samples(tmp_path):
    raw = snapshot()
    raw["SPY"]["dailyBar"] = raw["SPY"]["minuteBar"]
    raw["SPY"]["prevDailyBar"] = raw["SPY"]["minuteBar"]
    result = await run(tmp_path, FakeClient(raw))
    assert result["run_observation_count"] == 5
    assert result["fresh_count"] == 3
    assert result["database"]["by_status"]["historical"] == 2
    delayed = await run(tmp_path / "delayed", FakeClient(), feed="delayed_sip")
    assert delayed["exit_code"] == 0
    assert delayed["fresh_count"] == 0
    assert delayed["database"]["by_status"] == {"historical": 3}


@pytest.mark.asyncio
async def test_missing_or_stale_market_clock_is_unknown_not_fresh(tmp_path):
    client = FakeClient(clock_status=503)
    result = await run(tmp_path, client)
    assert result["exit_code"] == 0
    assert result["market_open"] is None
    assert result["fresh_count"] == 0
    assert result["database"]["by_status"] == {"unknown_market_clock": 3}
    assert result["errors"]["http_503"] == 3
    stale = FakeClient()
    stale.clock_payload = {
        "is_open": True,
        "timestamp": (NOW - timedelta(hours=2)).isoformat(),
    }
    result = await run(tmp_path / "stale-clock", stale)
    assert result["market_open"] is None
    assert result["fresh_count"] == 0
    assert result["errors"]["invalid_market_clock"] == 1


@pytest.mark.asyncio
async def test_retries_are_bounded_and_exception_or_json_echo_cannot_leak_keys(
    tmp_path,
):
    client = FakeClient()
    client.failures_left = 2
    client.snapshots["SPY"]["latestTrade"].update(
        {
            "debug": CREDENTIALS.secret,
            "api_key": CREDENTIALS.key,
            CREDENTIALS.key: CREDENTIALS.secret,
        }
    )
    result = await run(tmp_path, client)
    assert result["exit_code"] == 0
    assert result["errors"]["ConnectError"] == 2
    assert client.clock.sleeps == [1, 2]
    assert len(client.calls) == 4
    assert_no_secrets(tmp_path)
    trade = next(row for row in rows(tmp_path) if row["kind"] == "latestTrade")
    assert "[REDACTED]" in trade["raw_json"]


@pytest.mark.asyncio
async def test_nonfinite_json_payload_never_becomes_an_observation(tmp_path):
    client = FakeClient(
        {"SPY": {"latestTrade": {"t": NOW.isoformat(), "p": float("nan")}}}
    )

    # Fake httpx serializes JSON strictly too. Return a deliberately invalid decoded object.
    async def get(url, **kwargs):
        class Response:
            status_code = 200

            def json(self):
                return client.snapshots

        return Response()

    client.get = get
    result = await run(tmp_path, client)
    assert result["exit_code"] != 0
    assert result["run_observation_count"] == 0
    assert rows(tmp_path) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"duration_seconds": -1},
        {"duration_seconds": float("inf")},
        {"interval_seconds": 0},
        {"interval_seconds": float("nan")},
        {"symbols": ()},
        {"symbols": ("SPY", "SPY")},
        {"symbols": ("SPY&api_key=leak",)},
        {"feed": "synthetic"},
    ],
)
def test_invalid_collection_configuration_rejected(tmp_path, kwargs):
    with pytest.raises(ValueError):
        collector.CollectionConfig(tmp_path, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,raw",
    [
        ("latestQuote", {"bp": 0, "ap": 601}),
        ("latestQuote", {"bp": -1, "ap": 601}),
        ("latestQuote", {"bp": 602, "ap": 601}),
        ("latestQuote", {"bp": "600", "ap": 601}),
        ("latestQuote", {"bp": 600}),
        ("latestQuote", {"bp": True, "ap": 601}),
        ("latestTrade", {"p": 0, "s": 1}),
        ("latestTrade", {"p": -1, "s": 1}),
        ("latestTrade", {"p": "600", "s": 1}),
        ("latestTrade", {"p": 600, "s": -1}),
        ("latestTrade", {"p": 600, "s": "100"}),
        ("latestTrade", {"p": 600, "s": 0.5}),
        ("latestTrade", {"p": 600}),
        ("latestTrade", {}),
        ("minuteBar", {"o": 10, "h": 9, "l": 11, "c": 10, "v": 100}),
        ("minuteBar", {"o": 12, "h": 11, "l": 9, "c": 10, "v": 100}),
        ("dailyBar", {"o": 10, "h": 11, "l": 9, "c": 8, "v": 100}),
        ("prevDailyBar", {"o": 10, "h": 11, "l": 9, "c": 12, "v": 100}),
        ("minuteBar", {"o": 10, "h": 11, "l": -1, "c": 10, "v": 100}),
        ("minuteBar", {"o": 10, "h": 11, "l": 9, "c": 0, "v": 100}),
        ("minuteBar", {"o": 10, "h": 11, "l": 9, "c": 10, "v": -1}),
        ("minuteBar", {"o": 10, "h": 11, "l": 9, "c": 10, "v": 1.5}),
        ("minuteBar", {"o": 10, "h": 11, "l": 9, "c": 10, "v": True}),
        ("minuteBar", {"o": 10, "h": 11, "l": 9, "c": 10}),
    ],
)
async def test_unusable_component_never_counts_as_valid_fresh_experience(
    tmp_path, kind, raw
):
    raw["t"] = NOW.isoformat()
    result = await run(tmp_path, FakeClient({"SPY": {kind: raw}}))
    assert result["exit_code"] != 0
    assert (
        result["run_observation_count"]
        == result["fresh_count"]
        == result["new_count"]
        == 0
    )
    assert result["run"]["invalid_payloads"] == 1
    assert result["error_count"] == 1
    assert rows(tmp_path) == []


@pytest.mark.parametrize(
    "kind,raw",
    [
        ("latestQuote", {"bp": float("nan"), "ap": 10}),
        ("latestQuote", {"bp": 10, "ap": float("inf")}),
        ("latestTrade", {"p": float("inf"), "s": 10}),
        ("latestTrade", {"p": 10, "s": float("nan")}),
        ("minuteBar", {"o": float("inf"), "h": 11, "l": 9, "c": 10, "v": 100}),
        ("dailyBar", {"o": 10, "h": 11, "l": 9, "c": 10, "v": float("inf")}),
    ],
)
def test_component_validation_rejects_nonfinite_fields(kind, raw):
    assert not collector.valid_component(kind, raw)


@pytest.mark.asyncio
async def test_malformed_component_does_not_discard_other_verified_source_records(
    tmp_path,
):
    raw = snapshot()
    raw["SPY"]["latestQuote"]["ap"] = 0
    result = await run(tmp_path, FakeClient(raw))
    assert result["exit_code"] == 0
    assert result["run_observation_count"] == result["fresh_count"] == 2
    assert result["run"]["invalid_payloads"] == 1
    assert {row["kind"] for row in rows(tmp_path)} == {"latestTrade", "minuteBar"}


def test_zero_volume_bar_and_zero_trade_size_are_source_values_not_fabricated():
    assert collector.valid_component("latestTrade", {"p": 601.25, "s": 0})
    assert collector.valid_component(
        "minuteBar", {"o": 10, "h": 10, "l": 10, "c": 10, "v": 0}
    )
