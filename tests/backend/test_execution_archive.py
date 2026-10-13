"""Synthetic unit fixtures only; none establish real historical profitability."""

import copy
import hashlib
import json
import tracemalloc
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from app.adapters.broker.monthly import MonthlyHistoricalBroker
from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.monthly import MonthlyTapeProvider
from app.config import Settings
from app.domain.monthly import SCENARIOS, HistoricalEvent, MonthlyRequest, fingerprint
from app.domain.schemas import Order
from app.services.alpha_profit_v4 import AlphaProfitV4Brain
from app.services.execution_archive import convert_archive
from app.services.historical_ingestion import HistoricalDatasetIngestor
from app.services.monthly_checkpoint import capture, decode, encode
from app.services.monthly_data import AlpacaHistoricalReader
from app.services.monthly_replay import MonthlyHistoricalReplay

NOW = datetime(2026, 9, 1, 14, tzinfo=UTC)


class MemoryRuns:
    row = None

    async def save(self, row):
        self.row = copy.deepcopy(row)

    async def latest(self):
        return copy.deepcopy(self.row)


async def raw_cache(tmp_path, transform=None, quotes=4):
    settings = Settings(_env_file=None, alpaca_paper_api_key=SecretStr("fixture"), alpaca_paper_secret_key=SecretStr("fixture"))
    end = NOW + timedelta(minutes=2)
    bodies = {
        "bars": [{"t": (NOW + timedelta(minutes=i)).isoformat(), "o": 100, "h": 101, "l": 99, "c": 100, "v": 1000} for i in range(3)],
        "quotes": [{"t": (NOW + timedelta(microseconds=i + 1)).isoformat(), "bp": 99.99, "ap": 100.01, "bs": 200, "as": 200, "c": ["R"]} for i in range(quotes)],
        "trades": [{"t": (NOW + timedelta(seconds=i)).isoformat(), "p": 100, "s": 1000, "c": ["@"], "i": i} for i in range(4)],
    }
    if transform:
        transform(bodies)
    def handler(request):
        kind = request.url.path.split("/")[-1]
        return httpx.Response(200, json={kind: bodies[kind], "next_page_token": None})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reader = AlpacaHistoricalReader(settings, client=client)
        ingestor = HistoricalDatasetIngestor(reader, tmp_path / "raw")
        queries = []
        for kind in bodies:
            queries.append(ingestor.query("SPY", kind, NOW, end, "sip"))
            await ingestor.download("SPY", kind, NOW, end)
    return settings, ingestor, queries


@pytest.mark.asyncio
async def test_parquet_conversion_preserves_timestamps_counts_and_never_certifies_missing_inputs(tmp_path):
    settings, ingestor, queries = await raw_cache(tmp_path)
    folder = tmp_path / "archive"
    manifest = convert_archive(ingestor, queries, folder, "2026-09")
    assert manifest["event_count"] == 10
    assert manifest["coverage"][0]["records"] == 2
    assert manifest["coverage"][0]["excluded_close_boundary_records"] == 1
    assert manifest["status"] == "CONVERTED_NOT_EXECUTABLE"
    assert manifest["official_validation"] == "INVALID" and manifest["net_pnl"] is None
    assert not manifest["quality"]["point_in_time_bars"] and not manifest["universe"]
    tape = MonthlyTapeProvider.load(settings, folder, NOW)
    assert not isinstance(tape._events, list)
    assert tape.latest("SPY", "quote") is None
    tape.set_clock(NOW + timedelta(microseconds=1))
    quote = tape.latest("SPY", "quote")
    assert quote.payload["source_timestamp_ns"] == int(NOW.timestamp() * 1e9) + 1000
    assert quote.payload["bid_size_shares"] == 200
    assert tape.latest("SPY", "bar") is None
    tape.set_clock(NOW + timedelta(minutes=1))
    assert (await tape.get_bars("SPY"))[-1].timestamp == NOW + timedelta(minutes=1)
    clone = tape.fork(NOW)
    assert clone.latest("SPY", "quote") is None
    assert clone.path == tape.path


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["descending", "duplicate_bar", "nan", "bad_candle", "missing_part", "incomplete"])
async def test_conversion_fails_closed_on_bad_raw_archives(tmp_path, problem):
    def change(bodies):
        if problem == "descending":
            bodies["quotes"].reverse()
        if problem == "duplicate_bar":
            bodies["bars"][1] = bodies["bars"][0]
        if problem == "bad_candle":
            bodies["bars"][0]["h"] = 10
        if problem == "nan":
            bodies["quotes"][0]["ap"] = "NaN"
    _, ingestor, queries = await raw_cache(tmp_path, change)
    if problem == "missing_part":
        (ingestor.location(queries[0]) / "page-000000.parquet").unlink()
    if problem == "incomplete":
        queries.append(ingestor.query("QQQ", "quotes", NOW, NOW + timedelta(minutes=2), "sip"))
    with pytest.raises((ValueError, RuntimeError)):
        convert_archive(ingestor, queries, tmp_path / "archive", "2026-09")
    assert not (tmp_path / "archive" / "manifest.json").exists()


@pytest.mark.asyncio
async def test_indexed_archive_integrity_checked_before_loading(tmp_path):
    settings, ingestor, queries = await raw_cache(tmp_path)
    folder = tmp_path / "archive"
    manifest = convert_archive(ingestor, queries, folder, "2026-09")
    with (folder / manifest["files"][0]["path"]).open("ab") as stream:
        stream.write(b"corruption")
    with pytest.raises(ValueError, match="checksum"):
        MonthlyTapeProvider.load(settings, folder, NOW)


@pytest.mark.asyncio
async def test_conversion_and_tape_access_do_not_materialize_large_tick_history(tmp_path):
    settings, ingestor, queries = await raw_cache(tmp_path, quotes=30000)
    folder = tmp_path / "archive"
    tracemalloc.start()
    manifest = convert_archive(ingestor, queries, folder, "2026-09")
    tape = MonthlyTapeProvider.load(settings, folder, NOW)
    count = sum(1 for _ in tape.execution_events(NOW, NOW + timedelta(seconds=1), "SPY"))
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert manifest["event_count"] == 30006
    assert count == 30001 and peak < 20_000_000


def event(kind, at, symbol="SPY", **extra):
    payload = {"quote": {"bid": 99.99, "ask": 100.01, "bid_size_shares": 20, "ask_size_shares": 20}, "trade": {"price": 100, "size": 1000}, "bar": {"open": 100, "high": 101, "low": 99, "close": 100, "volume": 1000}}[kind]
    return HistoricalEvent(kind=kind, symbol=symbol, timestamp=at, available_at=at + timedelta(minutes=1) if kind == "bar" else at, payload={**payload, **extra})


def recovery_run(tmp_path):
    settings = Settings(_env_file=None, nancy_monthly_archive_dir=str(tmp_path))
    runtime = SimpleNamespace(settings=settings, alpha=AlphaProfitV4Brain(settings), market_data=SimpleNamespace())
    run = MonthlyHistoricalReplay(runtime, MemoryRuns())
    events = [event("bar", NOW - timedelta(days=i, minutes=2)) for i in range(1, 21)]
    events += [event("bar", NOW - timedelta(minutes=2))]
    events += [event(kind, NOW + timedelta(seconds=i)) for i in range(121) for kind in ("quote", "trade")]
    folder = tmp_path / "2026-09"
    folder.mkdir()
    raw = "\n".join(e.model_dump_json() for e in events).encode()
    (folder / "fixture.jsonl").write_bytes(raw)
    manifest = {"source": "TEST_FIXTURE", "real_data": False, "files": [{"path": "fixture.jsonl", "sha256": hashlib.sha256(raw).hexdigest()}], "universe": {"2026-09-01": {"symbols": ["SPY"], "available_at": NOW.isoformat()}}}
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return run, manifest


@pytest.mark.asyncio
async def test_exact_restart_preserves_scanner_journal_clock_and_no_production_mutation(tmp_path):
    run, manifest = recovery_run(tmp_path)
    production_hash = fingerprint(capture(run.runtime.alpha, "alpha"))
    await run.start(MonthlyRequest(scenario="baseline"), auto_loop=False)
    # Intentionally isolated, non-executable synthetic controller fixture.
    run.record["state"] = "RUNNING"
    run._sessions_plan = [{"date": "2026-09-01", "open": NOW, "close": NOW + timedelta(minutes=2)}]
    run.record["sessions"] = [{"date": "2026-09-01", "open": NOW.isoformat(), "close": (NOW + timedelta(minutes=2)).isoformat()}]
    run.record["freeze"]["data_manifest_sha256"] = fingerprint(manifest)
    run._tape = MonthlyTapeProvider.load(run.settings, tmp_path / "2026-09", NOW)
    await run.step()
    assert run.record["checkpoint"]["version"] == 2
    expected = copy.deepcopy(run.record["checkpoint"]["state"])
    restored = MonthlyHistoricalReplay(run.runtime, run.repository)
    await restored.initialize()
    assert restored.record["state"] == "PAUSED", restored.record["blockers"]
    assert restored._task is None and restored._active[1].clock.isoformat() == expected["clock"]
    restored._checkpoint()
    assert restored.record["checkpoint"]["state"] == expected
    await run.step()
    await restored.step()
    assert run._active[2].snapshot_state() == restored._active[2].snapshot_state()
    assert run._active[3].status.trades_today == restored._active[3].status.trades_today
    assert fingerprint(capture(run.runtime.alpha, "alpha")) == production_hash


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["checksum", "source", "settings", "archive", "legacy"])
async def test_restart_uncertainty_never_resumes(tmp_path, bad):
    run, manifest = recovery_run(tmp_path)
    await run.start(MonthlyRequest(scenario="baseline"), auto_loop=False)
    run.record["state"] = "RUNNING"
    run.record["freeze"]["data_manifest_sha256"] = fingerprint(manifest)
    run._checkpoint()
    if bad == "checksum":
        run.record["checkpoint"]["sha256"] = "bad"
    elif bad in {"source", "settings"}:
        run.record["freeze"][bad + "_hash"] = "bad"
    elif bad == "archive":
        (tmp_path / "2026-09" / "fixture.jsonl").write_text("tamper")
    else:
        run.record["checkpoint"] = {"broker": {}}
    await run.repository.save(run.record)
    restored = MonthlyHistoricalReplay(run.runtime, run.repository)
    await restored.initialize()
    assert restored.record["state"] == "INCOMPLETE" and restored._active is None and restored._task is None
    assert restored.record["official_validation"] == "INVALID"


@pytest.mark.asyncio
async def test_partial_fill_pending_latency_and_duplicate_protection_survive_restore(tmp_path):
    run, _ = recovery_run(tmp_path)
    tape = MonthlyTapeProvider.load(run.settings, tmp_path / "2026-09", NOW)
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(await tape.get_quote("SPY"))
    order = await broker.submit_order(Order(symbol="SPY", qty=10, side="buy", order_type="market"))
    assert 0 < order.filled_qty < 10 and broker.pending
    state = json.loads(json.dumps(broker.snapshot_state()))
    restored = MonthlyHistoricalBroker(tape.fork(tape.clock), 2000, SCENARIOS["baseline"])
    restored.restore_state(state)
    before = len(restored.fills)
    duplicate = await restored.submit_order(order.model_copy(deep=True))
    assert duplicate.filled_qty == order.filled_qty and len(restored.fills) == before
    await broker.advance(NOW + timedelta(seconds=15))
    await restored.advance(NOW + timedelta(seconds=15))
    assert broker.fills == restored.fills and broker.snapshot_state() == restored.snapshot_state()
    paper = PaperBroker(2000)
    assert paper.account.cash == 2000 and not paper.orders and not paper.positions
    state["account"]["mode"] = "paper"
    with pytest.raises(ValueError, match="mode"):
        restored.restore_state(state)


def test_checkpoint_codec_rejects_arbitrary_types_and_retains_typed_collections():
    alpha = AlphaProfitV4Brain(Settings(_env_file=None))
    alpha.discovery_setup_stats["fixture"].sample_size = 12
    state = decode(capture(alpha, "alpha"))
    assert state["discovery_setup_stats"]["fixture"].sample_size == 12
    assert state["discovery_setup_stats"]["new"].sample_size == 0
    assert decode(encode({("key", NOW): {1, 2}})) == {("key", NOW): {1, 2}}
    with pytest.raises(KeyError):
        decode({"type": "os.system", "value": "echo forbidden"})
    with pytest.raises(ValueError):
        encode(object())


def test_single_session_request_uses_exchange_calendar_and_does_not_silently_include_month(tmp_path):
    run, _ = recovery_run(tmp_path)
    assert len(run._sessions(MonthlyRequest(session_date=date(2026, 9, 1)))) == 1
    assert run._sessions(MonthlyRequest(session_date=date(2026, 9, 7))) == []
    with pytest.raises(ValueError):
        MonthlyRequest(session_date=date(2026, 8, 31)).dates()
