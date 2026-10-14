"""Recording/replay fixtures are not claims of complete real market observation."""

import asyncio
import copy
import json
import sqlite3
from types import SimpleNamespace

import pytest

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.enums import OrderStatus, TradingMode
from app.domain.research import RecordingRequest
from app.domain.schemas import AccountSnapshot, Order, PaperSessionStatus
from app.services.alpha_profit_v4 import (
    AlphaProfitV4Brain,
    AlphaProfitV4RiskManager,
    build_v4_alpha_scanner,
)
from app.services.forward_recorder import ForwardRecorder, component_state
from app.services.forward_replay import replay_recording
from app.services.forward_store import ForwardStore, private_payload
from app.services.market_clock import MarketClock


def frozen():
    return {"source_hash": "fixture", "settings_hash": "fixture", "feed": "iex"}


def make_runtime(tmp_path):
    settings = Settings(_env_file=None, nancy_phase14_dir=str(tmp_path), nancy_forward_segment_events=100)
    alpha = AlphaProfitV4Brain(settings)
    provider = AlpacaBasicProvider(settings)
    scanner = build_v4_alpha_scanner(provider, settings, alpha)
    scanner.market_clock = MarketClock(settings)
    broker = PaperBroker()
    async def noop(*args, **kwargs):
        return None
    trader = SimpleNamespace(status=PaperSessionStatus(), positions={}, strategy_policy=None)
    supervisor = SimpleNamespace(schedule=SimpleNamespace(enabled=False), pulse=noop, verify=noop)
    return SimpleNamespace(settings=settings, trading_mode=TradingMode.PAPER, alpha=alpha, market_data=provider, scanner=scanner, broker=broker, paper_session=trader, risk=AlphaProfitV4RiskManager(settings, alpha), autonomy=supervisor, repository=SimpleNamespace())


def test_authenticated_ordered_rotated_recordings_and_duplicate_observations(tmp_path):
    settings = Settings(_env_file=None, nancy_forward_segment_events=100)
    store = ForwardStore(tmp_path, settings)
    identifier = store.start(frozen(), "OBSERVATION_ONLY")
    for number in range(120):
        store.emit("market.raw", {"message": {"T": "t", "S": "SPY", "i": number//2, "t": "2026-10-14T14:00:00Z", "p": 100}})
    store.flush(True)
    result = store.verify(identifier)
    assert result["event_count"] == 121 and result["integrity"] == "VERIFIED"
    rows = list(store.events(identifier))
    assert [r["sequence"] for r in rows] == list(range(1, 122))
    assert rows[2]["payload"]["identical_payload_observed_before_sequence"] == 2
    assert len(store.manifest(identifier)["segments"]) == 1
    assert result["continuity"] != "VERIFIED"
    with sqlite3.connect(store.directory(identifier)/"active.sqlite3") as db, pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("DELETE FROM events")


def test_recording_authentication_and_retention_fail_closed(tmp_path):
    store = ForwardStore(tmp_path, Settings(_env_file=None))
    identifier = store.start(frozen(), "OBSERVATION_ONLY")
    store.emit("quote", {"bid": 100})
    store.flush(True)
    path = store.directory(identifier)/"manifest.json"
    original = path.read_text()
    value = json.loads(original)
    value["event_count"] = 999
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="authentication"):
        store.verify(identifier)
    path.write_text(original)
    store.retain(identifier)
    with pytest.raises(ValueError, match="expired"):
        store.verify(identifier)


def test_corrupted_event_timestamp_and_hash_are_detected(tmp_path):
    store = ForwardStore(tmp_path, Settings(_env_file=None))
    identifier = store.start(frozen(), "OBSERVATION_ONLY")
    store.flush(True)
    with sqlite3.connect(store.directory(identifier)/"active.sqlite3") as db:
        db.execute("DROP TRIGGER event_no_update")
        db.execute("UPDATE events SET received_at='naive',payload='{}'")
    with pytest.raises(ValueError, match="checksum"):
        store.verify(identifier)


def test_restart_preserves_sequences_and_marks_gap_not_complete(tmp_path):
    settings = Settings(_env_file=None)
    old = ForwardStore(tmp_path, settings)
    identifier = old.start(frozen(), "OBSERVATION_ONLY")
    old.emit("event", {"a": 1})
    old.flush(True)
    resumed = ForwardStore(tmp_path, settings)
    resumed.start(frozen(), "OBSERVATION_ONLY", identifier)
    resumed.emit("event", {"a": 2})
    resumed.flush(True)
    assert resumed.verify(identifier)["event_count"] == 4
    assert resumed.manifest(identifier)["restart_gap"]
    assert resumed.verify(identifier)["continuity"] == "PARTIAL"


def test_secret_redaction_and_bounded_payload_failure(tmp_path):
    assert private_payload({"api_key": "sensitive", "headers": {"Authorization": "secret"}, "database_url": "credentials", "account_id": "private"})["api_key"] == "REDACTED"
    store = ForwardStore(tmp_path, Settings(_env_file=None))
    store.start(frozen(), "OBSERVATION_ONLY")
    store.emit("too large", {"data": "x"*(2*1024**2)})
    assert store.metadata["state"] == "FAULT"
    store.flush(True)
    assert store.metadata["state"] == "FAULT"


@pytest.mark.asyncio
async def test_observation_does_not_authorize_orders_or_modify_accounts(tmp_path):
    runtime = make_runtime(tmp_path)
    recorder = ForwardRecorder(runtime)
    before = copy.deepcopy(runtime.broker.snapshot_state())
    await recorder.start(RecordingRequest())
    result = await runtime.broker.submit_order(Order(symbol="SPY", qty=1, side="buy"))
    assert result.status == OrderStatus.REJECTED and "OBSERVATION" in result.rejection_reason
    assert runtime.broker.snapshot_state() == before
    assert not runtime.autonomy.schedule.enabled
    assert recorder.active
    await recorder.stop()
    assert recorder.status()["coverage"]["paper_orders"] == "NOT_APPLICABLE"
    assert component_state(runtime.alpha, "alpha")  # No closure injected into the production brain.


@pytest.mark.asyncio
async def test_authorized_paper_requires_confirmation_and_fault_blocks_new_orders(tmp_path):
    runtime = make_runtime(tmp_path)
    recorder = ForwardRecorder(runtime)
    with pytest.raises(ValueError, match="confirmation"):
        await recorder.start(RecordingRequest(mode="AUTHORIZED_PAPER_CAPTURE"))
    await recorder.start(RecordingRequest(mode="AUTHORIZED_PAPER_CAPTURE", confirm_paper_capture=True))
    recorder.store.fault("fixture persistence failure")
    await asyncio.sleep(0)
    result = await runtime.broker.submit_order(Order(symbol="SPY", qty=1, side="buy"))
    assert result.status == OrderStatus.REJECTED and not runtime.broker.orders
    assert any("Forward recorder fault" in text for text in runtime.paper_session.status.entry_blockers)
    await recorder.stop()


@pytest.mark.asyncio
async def test_recorded_scanner_recomputes_and_detects_real_divergence(tmp_path, monkeypatch):
    runtime = make_runtime(tmp_path)
    recorder = ForwardRecorder(runtime)
    await recorder.start(RecordingRequest())
    result = await runtime.scanner.scan_snapshot(AccountSnapshot(), [], 0, 2)
    assert result.metrics.symbols_scanned == 2
    await recorder.stop()
    session = recorder.status()["session_id"]
    report = await replay_recording(recorder, session)
    assert report["tested"] == 1 and report["matched"] == 1 and report["broker_orders_submitted"] == 0
    original = AlphaProfitV4Brain.observe_market
    def alter(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self.features[args[0]] = {"changed": 1}
    monkeypatch.setattr(AlphaProfitV4Brain, "observe_market", alter)
    diverged = await replay_recording(recorder, session)
    assert diverged["diverged"] == 1 and diverged["first_divergence"]
