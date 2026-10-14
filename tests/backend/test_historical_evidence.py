"""Research fixtures must never promote incomplete evidence into executable trading."""

import importlib.util
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pandas as pd
import pytest
from pydantic import SecretStr

from app.adapters.broker.monthly import MonthlyHistoricalBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.adapters.market_data.monthly import MonthlyTapeProvider
from app.config import Settings
from app.domain.historical_features import MINUTE_NS, TradeFeatureBuilder, minute_rule
from app.domain.monthly import MonthlyRequest
from app.services.alpha_profit_v4 import AlphaProfitV4Brain
from app.services.execution_archive import convert_archive
from app.services.historical_evidence import cached_session_coverage, capability_report
from app.services.historical_ingestion import HistoricalDatasetIngestor, atomic_json, digest_file
from app.services.monthly_replay import MonthlyHistoricalReplay
from app.services.research_features import ResearchFeatureReader, reconstruct_session

OPEN = datetime(2026, 9, 1, 13, 30, tzinfo=UTC)
START = pd.Timestamp(OPEN).value


def trade(ns, price=100, size=100, identifier=1, conditions=None, tape="B"):
    return {"t": pd.Timestamp(ns, tz="UTC").isoformat(), "p": price, "s": size, "i": identifier, "x": "P", "z": tape, "c": [" "] if conditions is None else conditions}


@pytest.mark.parametrize("tape,conditions,expected", [
    ("B", [" "], (True, True, True)),
    ("C", ["@"], (True, True, True)),
    ("B", [" ", "I"], (False, False, True)),
    ("C", ["@", "4", "I"], (False, False, True)),
    ("B", ["B"], (False, False, True)),
    ("C", ["B"], (True, True, True)),
    ("C", ["G"], (False, False, True)),
    ("B", ["9"], (False, False, False)),
    ("B", ["@"], None),
    ("O", ["@"], None),
    ("B", [], None),
    ("B", ["UNKNOWN"], None),
    ("B", [{}], None),
])
def test_tape_specific_minute_update_rules(tape, conditions, expected):
    assert minute_rule(tape, conditions) == expected


def test_raw_prefix_and_closed_bar_never_read_future_prices_or_volume():
    builder = TradeFeatureBuilder("SPY", START, START + MINUTE_NS * 2)
    builder.observe(trade(START + 100, size=100), START + 100)
    with pytest.raises(ValueError, match="Future"):
        builder.prefix(START + 999)
    assert builder.prefix(START + 1000)["known_regular_session_volume"] == 100
    with pytest.raises(ValueError, match="Future"):
        builder.completed(START + MINUTE_NS - 1)
    builder.observe(trade(START + 10_000, price=999, size=3, identifier=2, conditions=[" ", "I"]), START + 10_000)
    assert builder.prefix(START + 10_000)["known_regular_session_volume"] == 103
    row = builder.observe(trade(START + MINUTE_NS, price=1000, identifier=3), START + MINUTE_NS)
    assert row["close"] == 100 and row["high"] == 100 and row["volume"] == 103
    assert row["availability_proven"] is False


def test_duplicate_conflicting_ids_unknown_conditions_and_resource_bounds():
    builder = TradeFeatureBuilder("SPY", START, START + MINUTE_NS * 2, max_minute_identities=2)
    first = trade(START)
    builder.observe(first, START)
    builder.observe(first, START)
    assert builder.cumulative_volume == 100 and builder.totals["duplicates_suppressed"] == 1
    builder.observe(trade(START, price=101), START)
    assert builder.totals["conflicting_identities"] == 1
    builder.observe(trade(START + 1, identifier=2, conditions=["?"]), START + 1)
    assert not builder.cumulative_complete and builder.totals["unknown_condition_trades"] == 1
    assert not builder.completed(START + MINUTE_NS)["feature_usable_for_research"]
    with pytest.raises(ValueError, match="budget"):
        builder.observe(trade(START + 2, identifier=3), START + 2)
    with pytest.raises(ValueError, match="chronological"):
        builder.observe(trade(START + 1), START + 1)


def test_timestamp_ties_only_invalidate_order_dependent_open_or_close():
    builder = TradeFeatureBuilder("SPY", START, START + MINUTE_NS)
    builder.observe(trade(START, identifier=1), START)
    builder.observe(trade(START + 1, price=101, identifier=2), START + 1)
    builder.observe(trade(START + 1, price=102, identifier=3), START + 1)
    assert builder.completed(START + MINUTE_NS)["open_close_order_ambiguous"]
    builder.observe(trade(START + 1, price=104, identifier=5), START + 1)
    assert len(builder.oc_last_prices) == 2
    builder.observe(trade(START + 2, price=103, identifier=4), START + 2)
    row = builder.completed(START + MINUTE_NS)
    assert row["equal_timestamp_order_ambiguities"] == 2
    assert row["feature_usable_for_research"] and not row["open_close_order_ambiguous"]


async def cache_fixture(tmp_path):
    settings = Settings(_env_file=None, nancy_monthly_archive_dir=str(tmp_path / "archives"), alpaca_paper_api_key=SecretStr("fixture"), alpaca_paper_secret_key=SecretStr("fixture"))
    end = OPEN + timedelta(hours=6, minutes=30)
    bodies = {
        "trades": [trade(START + 1, size=1000), trade(START + 2_000_000_000, price=999, size=3, identifier=2, conditions=[" ", "I"]), trade(START + 30_000_000_000, price=101, size=500, identifier=3), trade(START + MINUTE_NS, price=102, size=200, identifier=4), trade(START + MINUTE_NS + 1_000_000_000, price=777, size=20, identifier=5, conditions=["B"]), trade(START + MINUTE_NS * 2 - 1, price=103, size=300, identifier=6), trade(START + MINUTE_NS * 2, price=104, size=50, identifier=7)],
        "bars": [{"t": OPEN.isoformat(), "o": 100, "h": 101, "l": 100, "c": 101, "v": 1503}, {"t": (OPEN + timedelta(minutes=1)).isoformat(), "o": 102, "h": 103, "l": 102, "c": 103, "v": 520}, {"t": (OPEN + timedelta(minutes=2)).isoformat(), "o": 104, "h": 104, "l": 104, "c": 104, "v": 50}],
        "quotes": [{"t": OPEN.isoformat(), "bp": 99.99, "ap": 100.01, "bs": 100, "as": 100, "c": ["R"]}],
    }
    def handler(request):
        kind = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={kind: bodies[kind], "next_page_token": None})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        from app.services.monthly_data import AlpacaHistoricalReader

        ingestor = HistoricalDatasetIngestor(AlpacaHistoricalReader(settings, client), tmp_path / "raw")
        queries = []
        for kind in bodies:
            queries.append(ingestor.query("SPY", kind, OPEN, end, "sip"))
            await ingestor.download("SPY", kind, OPEN, end)
    archive = Path(settings.nancy_monthly_archive_dir) / "2026-09"
    manifest = convert_archive(ingestor, queries, archive, "2026-09")
    return settings, ingestor, archive, manifest


@pytest.mark.asyncio
async def test_reconstruction_cache_asof_and_execution_separation(tmp_path, monkeypatch):
    settings, ingestor, archive, original = await cache_fixture(tmp_path)
    before = digest_file(archive / "manifest.json")
    output = tmp_path / "features"
    result = reconstruct_session(settings, ingestor, archive, date(2026, 9, 1), "SPY", output)
    assert result["comparison"]["matched_fields"] == {"open": 3, "high": 3, "low": 3, "close": 3, "volume": 3}
    assert result["comparison"]["missing_regular_intervals"] == 387
    assert not result["comparison"]["full_regular_session_interval_coverage"]
    assert result["usage"] == "RESEARCH_ONLY" and result["net_pnl"] is None
    assert digest_file(archive / "manifest.json") == before
    assert original["quality"]["point_in_time_bars"] is False
    reader = ResearchFeatureReader(output)
    at = reader.asof("SPY", OPEN + timedelta(seconds=59))
    assert at["bars"] == [] and at["regular_session_volume"]["known_volume"] == 1503
    at = reader.asof("SPY", OPEN + timedelta(minutes=1))
    assert at["bars"][-1]["close"] == 101
    assert at["regular_session_volume"]["known_volume"] == 1703
    with pytest.raises(ValueError, match="timezone"):
        reader.asof("SPY", "2026-09-01T10:15:00")
    with pytest.raises(ValueError, match="scope"):
        reader.asof("QQQ", OPEN)
    def forbid(*args, **kwargs):
        raise AssertionError("Cached feature output should not reconstruct raw pages again")
    monkeypatch.setattr("app.services.research_features.raw_records", forbid)
    assert reconstruct_session(settings, ingestor, archive, date(2026, 9, 1), "SPY", output)["cache_reused"]
    atomic_json(output / "manifest.json", result)
    with pytest.raises(ValueError, match="Research"):
        MonthlyTapeProvider.load(settings, output, OPEN)


@pytest.mark.asyncio
async def test_source_or_sidecar_corruption_never_certifies_evidence(tmp_path):
    settings, ingestor, archive, _ = await cache_fixture(tmp_path)
    output = tmp_path / "features"
    result = reconstruct_session(settings, ingestor, archive, date(2026, 9, 1), "SPY", output)
    with (output / result["file"]["path"]).open("ab") as stream:
        stream.write(b"tamper")
    with pytest.raises(ValueError, match="checksum"):
        ResearchFeatureReader(output)
    with pytest.raises(ValueError, match="checksum"):
        reconstruct_session(settings, ingestor, archive, date(2026, 9, 1), "SPY", output)


@pytest.mark.asyncio
async def test_quality_flags_and_universe_labels_cannot_self_certify_execution(tmp_path, monkeypatch):
    settings, _, archive, manifest = await cache_fixture(tmp_path)
    manifest["quality"].update(point_in_time_bars=True, historical_halts_complete=True, corporate_actions_complete=True)
    manifest["universe"] = {"2026-09-01": {"symbols": ["SPY"], "available_at": OPEN.isoformat()}}
    atomic_json(archive / "manifest.json", manifest)
    runtime = SimpleNamespace(settings=settings, alpha=AlphaProfitV4Brain(settings), market_data=AlpacaBasicProvider(settings))
    class MemoryRepository:
        async def save(self, record):
            self.record = record
    replay = MonthlyHistoricalReplay(runtime, MemoryRepository())
    async def forbid(*args):
        raise AssertionError("Unverified quality metadata reached an order")
    monkeypatch.setattr(MonthlyHistoricalBroker, "submit_order", forbid)
    preflight = await replay.preflight(MonthlyRequest(session_date=date(2026, 9, 1), validation_category="RETROSPECTIVE"))
    assert not preflight["ready"] and not preflight["execution_evidence"]["execution_verified"]
    assert len(preflight["execution_evidence"]["unverified_quality_assertions"]) == 3
    assert any("cannot self-certify" in blocker for blocker in preflight["blockers"])
    tape = MonthlyTapeProvider.load(settings, archive, OPEN)
    row = cached_session_coverage(tape, replay._sessions(MonthlyRequest(session_date=date(2026, 9, 1))))[0]
    assert row["trade"]["records"] == 7 and row["trade"]["frozen_filter_eligible"] == 0
    assert row["quote"]["missing_production_volume_inputs"] == 1
    result = await replay.start(MonthlyRequest(session_date=date(2026, 9, 1), validation_category="RETROSPECTIVE"), auto_loop=False)
    assert result["state"] == "INCOMPLETE" and replay._active is None and replay._task is None
    await replay.step()
    assert replay.record["state"] == "INCOMPLETE" and replay.record["broker_orders_transmitted"] == 0


def load_cli():
    path = Path(__file__).parents[2] / "scripts" / "historical_evidence.py"
    spec = importlib.util.spec_from_file_location("historical_evidence_cli", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_failed_gates_never_contact_runtime_or_alpaca_and_public_report_is_redacted(monkeypatch):
    module = load_cli()
    def forbid(*args, **kwargs):
        raise AssertionError("Failed gates attempted HTTP/broker execution")
    monkeypatch.setattr(httpx, "AsyncClient", forbid)
    result = await module.attempt_verified_session({"ready": False}, MonthlyRequest(), "http://127.0.0.1:8000")
    assert not result["started"] and result["net_pnl"] is None
    result = await module.attempt_verified_session({"ready": True, "execution_evidence": {"execution_verified": False}}, MonthlyRequest(), "http://127.0.0.1:8000")
    assert not result["started"]
    private = {"asof_diagnostic": {"bars": ["licensed"]}, "research_features": {"file": {"path": "private"}, "comparison": {"mismatch_examples": [{"price": 100}], "matched_fields": {"close": 3}}}}
    exported = module.public_report(private)
    assert "asof_diagnostic" not in exported and "file" not in exported["research_features"]
    assert "mismatch_examples" not in exported["research_features"]["comparison"]
    assert exported["research_features"]["comparison"]["matched_fields"] == {"close": 3}


@pytest.mark.parametrize("session", [date(2026, 9, 5), date(2026, 9, 7)])
def test_weekends_holidays_do_not_create_synthetic_sessions(tmp_path, session):
    with pytest.raises(ValueError, match="No exchange"):
        reconstruct_session(Settings(_env_file=None), None, tmp_path, session, "SPY", tmp_path)


def test_capability_report_retrospective_is_not_historical_asof_validation():
    manifest = {"real_data": True, "source": "alpaca", "feed": "sip"}
    retro = capability_report(manifest)
    historic = capability_report(manifest, "HISTORICAL_AS_OF")
    assert not retro["execution_verified"] and retro["official_validation"] == "INVALID"
    assert not next(r for r in retro["capabilities"] if r["capability"] == "preperiod_model_provenance")["required"]
    assert next(r for r in historic["capabilities"] if r["capability"] == "preperiod_model_provenance")["required"]
