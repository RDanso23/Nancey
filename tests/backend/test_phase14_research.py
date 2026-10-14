"""Synthetic fixtures test research mechanisms, never September profitability."""

import copy
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from test_monthly_historical import NOW, event, make_tape

from app.adapters.broker.research import ResearchBroker
from app.adapters.market_data.research import normalized_research_trade
from app.config import Settings
from app.domain.enums import OrderStatus, TradingMode
from app.domain.monthly import SCENARIOS
from app.domain.monthly_performance import monthly_metrics
from app.domain.research import ResearchRequest
from app.domain.schemas import Order
from app.persistence.evidence import IsolatedResearchRepository
from app.services.alpha_profit_v4 import AlphaProfitV4Brain
from app.services.research_backtest import ResearchBacktest


@pytest.mark.parametrize("tape,conditions,eligible", [("A", [" "], True), ("B", [" "], True), ("C", ["@"], True), ("B", [" ", "I"], False), ("B", ["B"], False), ("C", ["B"], True), ("C", [], False), ("B", ["?"], False), ("O", ["@"], False)])
def test_research_normalization_retains_raw_codes(tape, conditions, eligible):
    raw = {"p": 100, "s": 10, "i": 10, "x": "P", "z": tape, "c": conditions}
    result = normalized_research_trade(raw, 1788271200000000001, "SPY")
    assert result.payload["research_eligible"] is eligible
    assert result.payload["raw_conditions"] == conditions and result.payload["raw_tape"] == tape
    assert result.payload["original_receipt_verified"] is False
    assert result.available_at == datetime(2026, 9, 1, 14, 0, 0, 1, tzinfo=UTC)


@pytest.mark.asyncio
async def test_research_broker_requires_reference_and_does_not_touch_paper():
    tape = make_tape([event("quote", 1)])
    tape.execution_reference_ready = False
    broker = ResearchBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(await tape.get_quote("MSFT"))
    result = await broker.submit_order(Order(symbol="MSFT", qty=2, side="buy"))
    assert result.status == OrderStatus.REJECTED and broker.account.cash == 2000
    assert broker.account.mode == TradingMode.RESEARCH_BACKTEST and broker.positions == {} and broker.fills == []


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", list(SCENARIOS))
async def test_research_execution_latency_fees_settlement_partial_unfilled_and_recovery(scenario):
    tape = make_tape([event("quote", .05, ask=90), event("quote", 1.2, bid=102, ask=102.02, ask_size_shares=50)])
    tape.execution_reference_ready = True  # TEST fixture reference, not a real receipt.
    broker = ResearchBroker(tape, 2000, SCENARIOS[scenario])
    broker.set_quote(await tape.get_quote("MSFT"))
    order = await broker.submit_order(Order(symbol="MSFT", qty=10, side="buy", order_type="market"))
    if scenario == "adverse":
        assert order.filled_qty == 0
    else:
        assert 0 < order.filled_qty < 10 and order.filled_avg_price >= 102.02
        assert order.fees > 0 and broker.fills[0]["mode"] == "HYPOTHETICAL_RESEARCH_FILL"
    state = copy.deepcopy(broker.snapshot_state())
    clone = ResearchBroker(tape, 2000, SCENARIOS[scenario])
    clone.restore_state(state)
    assert clone.account.cash == broker.account.cash and clone.daily_entry_ids == broker.daily_entry_ids
    assert clone.account.mode == TradingMode.RESEARCH_BACKTEST
    await clone.cancel_all_orders()
    assert not clone.pending
    await broker.get_account()
    assert monthly_metrics(broker, [], [])["reconciliation"]["reconciled"]


@pytest.mark.asyncio
async def test_research_daily_cap_reserves_pending_entries():
    tape = make_tape()
    tape.execution_reference_ready = True
    broker = ResearchBroker(tape, 2000, SCENARIOS["baseline"])
    broker.daily_entry_ids[NOW.date().isoformat()] = ["a", "b", "c", "d"]
    order = await broker.submit_order(Order(symbol="MSFT", qty=1, side="buy"))
    assert order.rejection_reason == "MAX_DAILY_TRADES" and not broker.fills


@pytest.mark.asyncio
async def test_isolated_research_checkpoint_and_journal_integrity(tmp_path):
    repo = IsolatedResearchRepository(tmp_path)
    record = {"id": "fixture", "state": "INCOMPLETE", "net_pnl": None, "pending_decision": {"tick": 1, "execution_allowed": False}}
    await repo.save(record)
    stored = await repo.latest()
    assert stored["official_validation"] == "INVALID" and stored["mode"] == "RETROSPECTIVE_RESEARCH_BACKTEST"
    assert next(iter(repo.decisions("fixture")))["execution_allowed"] is False
    await repo.save({**record, "pending_decision": {"tick": 1, "execution_allowed": False}})
    with pytest.raises(ValueError, match="Duplicate"):
        await repo.save({**record, "pending_decision": {"tick": 1, "execution_allowed": True}})


@pytest.mark.asyncio
async def test_missing_data_never_becomes_zero_trade_profit_and_calendar_covers_21(tmp_path):
    settings = Settings(_env_file=None, nancy_monthly_archive_dir=str(tmp_path / "absent"), nancy_phase14_dir=str(tmp_path))
    runtime = SimpleNamespace(settings=settings, alpha=AlphaProfitV4Brain(settings))
    engine = ResearchBacktest(runtime)
    dates = engine._sessions(ResearchRequest(session_date=None))
    assert len(dates) == 21 and not any(d["date"] == "2026-09-07" for d in dates)
    result = await engine.start(ResearchRequest(), auto_loop=False)
    assert result["state"] == "INCOMPLETE" and result["net_pnl"] is None and not result["financial_run_completed"]
    assert runtime.alpha.features == {} and not engine._active
    with pytest.raises(ValueError, match="No research"):
        await engine.preflight(ResearchRequest(session_date=date(2026, 9, 7)))


@pytest.mark.asyncio
async def test_diagnostic_pause_stop_and_strict_mode_contract(tmp_path):
    settings = Settings(_env_file=None)
    engine = ResearchBacktest(SimpleNamespace(settings=settings, alpha=AlphaProfitV4Brain(settings)), tmp_path)
    engine.record = {"id": "test", "state": "DIAGNOSTIC_RUNNING", "request": ResearchRequest().model_dump(mode="json"), "freeze": {}, "scenarios": {}, "blockers": []}
    assert (await engine.control("pause"))["state"] == "PAUSED"
    assert (await engine.control("stop"))["state"] == "STOPPED"
    with pytest.raises(ValueError):
        await engine.control("resume")
    with pytest.raises(ValueError):
        ResearchRequest(validation_category="HISTORICAL_AS_OF")
