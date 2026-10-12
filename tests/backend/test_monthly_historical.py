"""Unit tapes are synthetic TEST FIXTURES, never official historical validation."""

import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from app.adapters.broker.monthly import MonthlyHistoricalBroker
from app.adapters.market_data.monthly import HistoricalDataUnavailable, MonthlyTapeProvider
from app.config import Settings
from app.domain.enums import OrderStatus, OrderType, SignalDirection
from app.domain.monthly import SCENARIOS, HistoricalEvent, MonthlyRequest, fingerprint
from app.domain.monthly_performance import monthly_metrics
from app.domain.schemas import Order, Quote, TradeJournalEntry
from app.persistence.monthly import MonthlyDecisionJournal
from app.services.alpha_profit_v4 import (
    AlphaProfitV4Brain,
    AlphaProfitV4PaperTrader,
    AlphaProfitV4RiskManager,
)
from app.services.monthly_data import AlpacaHistoricalReader
from app.services.monthly_replay import (
    MonthlyHistoricalReplay,
    evidence_snapshot,
    freeze_production,
)

NOW = datetime(2026, 9, 1, 14, 0, tzinfo=UTC)


def event(kind, offset=0, symbol="MSFT", **payload):
    at = NOW + timedelta(seconds=offset)
    defaults = {"quote": {"bid": 99.99, "ask": 100.01, "bid_size_shares": 1000, "ask_size_shares": 1000}, "trade": {"price": 100, "size": 1000}, "bar": {"open": 100, "high": 101, "low": 99, "close": 100, "volume": 200000}, "halt": {}, "resume": {}, "news": {"headline": "Fixture"}}
    return HistoricalEvent(kind=kind, symbol=symbol, timestamp=at, available_at=at + timedelta(minutes=1) if kind == "bar" else at, payload={**defaults[kind], **payload})


def make_tape(extra=(), settings=None, clock=NOW):
    settings = settings or Settings(_env_file=None)
    warmup = [event("bar", -86400 * day) for day in range(1, 21)]
    warmup.append(event("bar", -120))
    return MonthlyTapeProvider(settings, {"source": "TEST_FIXTURE", "real_data": False, "universe": {"2026-09-01": {"symbols": ["MSFT"], "available_at": "2026-09-01T13:30:00+00:00"}}}, [*warmup, event("quote"), event("trade"), *extra], clock)


class MemoryRuns:
    def __init__(self):
        self.row = None

    async def save(self, row):
        self.row = copy.deepcopy(row)

    async def latest(self):
        return copy.deepcopy(self.row)


def controller(tmp_path):
    settings = Settings(_env_file=None, nancy_monthly_archive_dir=str(tmp_path))
    runtime = SimpleNamespace(settings=settings, alpha=AlphaProfitV4Brain(settings), market_data=SimpleNamespace())
    return MonthlyHistoricalReplay(runtime, MemoryRuns())


@pytest.mark.asyncio
async def test_quotes_bars_news_and_universe_never_expose_future_data():
    tape = make_tape([event("quote", 60, ask=1000), event("trade", 60, price=1000), event("bar", 0, close=1000), event("news", 60)])
    assert (await tape.get_quote("MSFT")).last == 100
    assert (await tape.get_bars("MSFT"))[-1].close == 100
    assert tape.visible("MSFT", "news") == []
    tape.set_clock(NOW + timedelta(seconds=60))
    assert (await tape.get_bars("MSFT"))[-1].close == 1000
    with pytest.raises(ValueError, match="backwards"):
        tape.set_clock(NOW)
    tape.manifest["universe"]["2026-09-01"]["available_at"] = "2026-09-01T15:00:00Z"
    with pytest.raises(HistoricalDataUnavailable, match="universe"):
        await tape.list_tradable_symbols()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["quote", "trade"])
async def test_missing_or_stale_historical_records_fail_closed(kind):
    tape = make_tape()
    tape._by_key[("MSFT", kind)] = []
    tape._times[("MSFT", kind)] = []
    with pytest.raises(HistoricalDataUnavailable):
        await tape.get_quote("MSFT")
    stale = make_tape(clock=NOW + timedelta(minutes=10))
    with pytest.raises(HistoricalDataUnavailable, match="DATA_STALE"):
        await stale.get_quote("MSFT")


@pytest.mark.asyncio
async def test_no_full_candle_before_completion_even_if_manifest_claims_safe():
    malformed = event("bar", -10)
    malformed.available_at = malformed.timestamp
    tape = make_tape([malformed])
    with pytest.raises(HistoricalDataUnavailable, match="completion"):
        await tape.get_bars("MSFT")


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", list(SCENARIOS))
async def test_market_fills_use_future_events_after_latency_not_decision_price(scenario):
    tape = make_tape([event("quote", .05, ask=90), event("quote", 1.2, bid=102, ask=102.02), event("trade", 1.3, price=102.01)])
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS[scenario])
    broker.set_quote(await tape.get_quote("MSFT"))
    order = await broker.submit_order(Order(symbol="MSFT", qty=2, side="buy", order_type="market"))
    assert order.status == OrderStatus.FILLED
    assert order.filled_avg_price >= 102.02
    assert order.filled_at >= NOW + timedelta(milliseconds=SCENARIOS[scenario].latency_ms)
    assert broker.account.cash < 2000 - 204.04
    assert all(f["timestamp"] != event("quote", .05).timestamp.isoformat() for f in broker.fills)


@pytest.mark.asyncio
async def test_marketable_limit_never_fills_outside_its_bound_and_cancels():
    tape = make_tape([event("quote", 1, ask=110)])
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(await tape.get_quote("MSFT"))
    order = await broker.submit_order(Order(symbol="MSFT", qty=2, side="buy", order_type=OrderType.MARKETABLE_LIMIT, limit_price=100.01))
    assert order.filled_qty == 0
    await broker.cancel_order(order.id)
    assert order.status == OrderStatus.CANCELED


@pytest.mark.asyncio
async def test_passive_limit_requires_prints_and_conservative_queue_volume():
    tape = make_tape([event("trade", 1, price=99, size=1000), event("trade", 2, price=99, size=1020)])
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(await tape.get_quote("MSFT"))
    order = await broker.submit_order(Order(symbol="MSFT", qty=10, side="buy", order_type="limit", limit_price=99))
    assert order.status == OrderStatus.FILLED
    assert broker.fills[0]["timestamp"] == (NOW + timedelta(seconds=2)).isoformat()
    assert order.filled_avg_price == 99


@pytest.mark.asyncio
async def test_partial_fill_and_duplicate_order_are_idempotent():
    tape = make_tape([event("quote", 1, ask_size_shares=20)])
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(await tape.get_quote("MSFT"))
    order = Order(symbol="MSFT", qty=5, side="buy", order_type="market", client_order_id="same")
    filled = await broker.submit_order(order)
    assert filled.status == OrderStatus.PARTIALLY_FILLED and filled.filled_qty == 1
    cash = broker.account.cash
    assert await broker.submit_order(order) is filled
    assert broker.account.cash == cash and len(broker.fills) == 1


@pytest.mark.asyncio
async def test_gap_stop_uses_actual_bid_not_stop_price():
    tape = make_tape([event("quote", 1), event("quote", 7, bid=90, ask=90.02), event("trade", 7.1, price=90.01)])
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(await tape.get_quote("MSFT"))
    await broker.submit_order(Order(symbol="MSFT", qty=2, side="buy", order_type="market"))
    broker.set_quote(await tape.get_quote("MSFT"))
    exit_order = await broker.submit_order(Order(symbol="MSFT", qty=2, side="sell", order_type="stop", stop_price=95))
    assert exit_order.filled_avg_price < 90
    assert not broker.positions


@pytest.mark.asyncio
async def test_stop_limit_gap_can_remain_unfilled():
    tape = make_tape([event("quote", 1), event("quote", 7, bid=90, ask=90.02)])
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(await tape.get_quote("MSFT"))
    await broker.submit_order(Order(symbol="MSFT", qty=2, side="buy", order_type="market"))
    broker.set_quote(await tape.get_quote("MSFT"))
    order = await broker.submit_order(Order(symbol="MSFT", qty=2, side="sell", order_type="stop_limit", stop_price=95, limit_price=94))
    assert order.filled_qty == 0 and order.status == OrderStatus.ACCEPTED
    assert broker.positions["MSFT"].qty == 2


@pytest.mark.asyncio
async def test_t_plus_one_cash_continuity_and_profit_reconciliation():
    tape = make_tape([event("quote", 1), event("quote", 7, bid=101, ask=101.02), event("trade", 7.1, price=101.01)])
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(await tape.get_quote("MSFT"))
    await broker.submit_order(Order(symbol="MSFT", qty=15, side="buy", order_type="market"))
    broker.set_quote(await tape.get_quote("MSFT"))
    await broker.submit_order(Order(symbol="MSFT", qty=15, side="sell", order_type="market"))
    account = await broker.get_account()
    assert account.buying_power < 500 < account.cash
    metrics = monthly_metrics(broker, [], [])
    assert metrics["reconciliation"]["reconciled"]
    assert metrics["net_pnl"] == pytest.approx(sum(t["net_pnl"] for t in metrics["completed_trade_ledger"]), abs=.01)
    assert metrics["expectancy"] == pytest.approx(metrics["average_winner"])
    assert metrics["fees"] == sum(f["fees"] for f in broker.fills)
    cash = account.cash
    broker.day_start_equity = account.equity
    tape.set_clock(NOW + timedelta(days=1))
    account = await broker.get_account()
    assert account.buying_power == round(cash, 2) and account.cash == cash
    assert account.day_pnl == 0 and account.week_pnl > 0
    assert account.month_pnl == metrics["net_pnl"]


@pytest.mark.asyncio
async def test_mixed_winner_loser_expectancy_fees_and_open_partial_reconcile():
    tape = make_tape([event("quote", 1), event("quote", 7, bid=101, ask=101.02), event("trade", 7.1, price=101.01), event("quote", 12, bid=99, ask=99.02), event("trade", 12.1, price=99.01)])
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(await tape.get_quote("MSFT"))
    await broker.submit_order(Order(symbol="MSFT", qty=4, side="buy", order_type="market"))
    broker.set_quote(await tape.get_quote("MSFT"))
    await broker.submit_order(Order(symbol="MSFT", qty=2, side="sell", order_type="market"))
    metrics = monthly_metrics(broker, [], [])
    assert metrics["reconciliation"]["reconciled"] and metrics["total_trades"] == 0
    broker.set_quote(await tape.get_quote("MSFT"))
    await broker.submit_order(Order(symbol="MSFT", qty=2, side="sell", order_type="market"))
    assert monthly_metrics(broker, [], [])["reconciliation"]["reconciled"]
    broker.account.cash += 1
    assert not monthly_metrics(broker, [], [])["reconciliation"]["reconciled"]


@pytest.mark.asyncio
async def test_insufficient_settled_buying_power_and_halts_reject_without_fill():
    tape = make_tape([event("halt", .5), event("quote", 1)])
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(await tape.get_quote("MSFT"))
    too_big = await broker.submit_order(Order(symbol="MSFT", qty=100, side="buy", order_type="market"))
    assert too_big.status == OrderStatus.REJECTED
    halted = await broker.submit_order(Order(symbol="MSFT", qty=2, side="buy", order_type="market"))
    assert halted.filled_qty == 0
    assert not broker.positions and not broker.fills


@pytest.mark.asyncio
@pytest.mark.parametrize("at", ["2026-09-05T14:00:00+00:00", "2026-09-07T14:00:00+00:00", "2026-11-27T18:01:00+00:00"])
async def test_historical_weekends_holidays_and_early_closes_prohibit_execution(at):
    tape = make_tape(clock=datetime.fromisoformat(at))
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(Quote(symbol="MSFT", bid=99, ask=100, last=99.5, volume=1_000_000, avg_volume=1_000_000, timestamp=tape.clock))
    order = await broker.submit_order(Order(symbol="MSFT", qty=1, side="buy", order_type="market"))
    assert order.status == OrderStatus.REJECTED and not broker.fills


@pytest.mark.asyncio
async def test_real_world_closed_clock_does_not_prevent_historical_session():
    tape = make_tape([event("quote", 1)])
    assert tape.status().orders_allowed
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(await tape.get_quote("MSFT"))
    assert (await broker.submit_order(Order(symbol="MSFT", qty=1, side="buy", order_type="market"))).filled_qty == 1


@pytest.mark.asyncio
async def test_scenario_execution_is_deterministic():
    async def run():
        tape = make_tape([event("quote", 1), event("quote", 7, bid=101, ask=101.02)])
        broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
        broker.set_quote(await tape.get_quote("MSFT"))
        await broker.submit_order(Order(symbol="MSFT", qty=2, side="buy", order_type="market"))
        broker.set_quote(await tape.get_quote("MSFT"))
        await broker.submit_order(Order(symbol="MSFT", qty=2, side="sell", order_type="market"))
        return fingerprint(broker.fills), monthly_metrics(broker, [], [])
    assert await run() == await run()


@pytest.mark.asyncio
async def test_multiple_historical_positions_share_one_settled_account():
    tape = make_tape([event("quote", 1), event("quote", 7, symbol="JPM")])
    broker = MonthlyHistoricalBroker(tape, 2000, SCENARIOS["baseline"])
    broker.set_quote(await tape.get_quote("MSFT"))
    await broker.submit_order(Order(symbol="MSFT", qty=2, side="buy", order_type="market"))
    broker.set_quote(Quote(symbol="JPM", bid=99.99, ask=100.01, last=100, volume=200000, avg_volume=200000, timestamp=tape.clock))
    await broker.submit_order(Order(symbol="JPM", qty=2, side="buy", order_type="market"))
    assert set(broker.positions) == {"MSFT", "JPM"}
    assert 1599 < broker.account.cash < 1600


@pytest.mark.asyncio
async def test_monthly_loop_zero_trade_days_continuous_capital_and_daily_reset(tmp_path):
    run = controller(tmp_path)
    await run.start(MonthlyRequest(scenario="baseline"), auto_loop=False)
    tape = make_tape([event("quote", 86400), event("trade", 86400), event("bar", 86400 - 120)])
    tape.manifest["universe"]["2026-09-02"] = {"symbols": ["MSFT"], "available_at": (NOW + timedelta(days=1)).isoformat()}
    run._tape = tape
    run._sessions_plan = [{"date": (NOW + timedelta(days=i)).date().isoformat(), "open": NOW + timedelta(days=i), "close": NOW + timedelta(days=i, seconds=5)} for i in range(2)]
    run.record["state"] = "RUNNING"  # Isolated short fixture sessions; never official.
    await run.step()
    broker = run._active[2]
    trader = run._active[3]
    trader.status.trades_today = 4
    await run.step()
    assert run._active[2] is broker and trader.status.trades_today == 0
    await run.step()
    assert run.record["state"] == "COMPLETED"
    result = run.record["scenarios"]["baseline"]
    assert result["metrics"]["total_trades"] == 0
    assert result["metrics"]["starting_balance"] == result["metrics"]["ending_balance"] == 2000
    assert len(result["daily_reports"]) == 2
    assert result["metrics"]["reconciliation"]["reconciled"]


@pytest.mark.asyncio
async def test_stale_history_cannot_reach_simulated_order(tmp_path, monkeypatch):
    run = controller(tmp_path)
    await run.start(MonthlyRequest(), auto_loop=False)
    run._tape = make_tape(clock=NOW)
    run._sessions_plan = [{"date": "2026-09-01", "open": NOW + timedelta(minutes=10), "close": NOW + timedelta(hours=1)}]
    run.record["state"] = "RUNNING"
    async def forbidden(*args):
        raise AssertionError("Stale history reached executable order")
    monkeypatch.setattr(MonthlyHistoricalBroker, "submit_order", forbidden)
    await run.step()
    assert run.record["state"] == "INCOMPLETE"
    assert any("DATA_STALE" in b for b in run.record["blockers"])


@pytest.mark.asyncio
async def test_bar_revisions_visible_only_after_publication_do_not_inflate_volume():
    old = event("bar", -120, close=80)
    revised = old.model_copy(deep=True)
    revised.available_at = NOW + timedelta(seconds=10)
    revised.payload["close"] = 90
    tape = make_tape([old, revised])
    assert (await tape.get_bars("MSFT"))[-1].close == 80
    volume = (await tape.get_quote("MSFT")).volume
    tape.set_clock(NOW + timedelta(seconds=10))
    assert (await tape.get_bars("MSFT"))[-1].close == 90
    assert (await tape.get_quote("MSFT")).volume == volume


@pytest.mark.asyncio
async def test_missing_archive_returns_incomplete_not_fabricated_zero_profit(tmp_path, monkeypatch):
    run = controller(tmp_path)
    async def network_forbidden(*args, **kwargs):
        raise AssertionError("No broker or network request is permitted")
    monkeypatch.setattr(httpx.AsyncClient, "post", network_forbidden)
    result = await run.start(MonthlyRequest())
    assert result["state"] == "INCOMPLETE" and result["broker_orders_transmitted"] == 0
    assert len(result["sessions"]) == 21 and "2026-09-07" not in [d["date"] for d in result["sessions"]]
    for scenario in result["scenarios"].values():
        assert scenario["net_pnl"] is None and scenario["ending_balance"] is None
    assert run._task is None
    assert any("evidence" in b for b in result["blockers"])


def test_freeze_excludes_credentials_and_preserves_strategy_settings(tmp_path):
    run = controller(tmp_path)
    run.settings.alpaca_paper_api_key = "secret"  # Pydantic accepts assignment; excluded, never serialized.
    snapshot = freeze_production(run.settings, run.runtime.alpha)
    assert len(snapshot["git_sha"]) == 40 and len(snapshot["settings_hash"]) == 64
    assert snapshot["settings"]["nancy_risk_profile"] == run.settings.nancy_risk_profile
    assert "alpaca_paper_api_key" not in snapshot["settings"]
    assert snapshot["source_files"]


@pytest.mark.asyncio
async def test_archive_integrity_and_future_model_rejection(tmp_path):
    run = controller(tmp_path)
    folder = tmp_path / "2026-09"
    folder.mkdir()
    raw = event("quote").model_dump_json().encode() + b"\n"
    (folder / "tape.jsonl").write_bytes(raw)
    manifest = {"month": "2026-09", "source": "alpaca", "real_data": True, "files": [{"path": "tape.jsonl", "sha256": hashlib.sha256(raw).hexdigest()}], "model_evidence": {"sha256": fingerprint(evidence_snapshot(run.runtime.alpha)), "available_at": "2026-10-01T00:00:00Z"}}
    (folder / "manifest.json").write_text(json.dumps(manifest))
    report = await run.preflight(MonthlyRequest())
    assert not report["ready"] and any("future-trained" in b for b in report["blockers"])
    (folder / "tape.jsonl").write_text("tampered")
    with pytest.raises(ValueError, match="checksum"):
        MonthlyTapeProvider.load(run.settings, folder, NOW)


@pytest.mark.asyncio
async def test_monthly_journal_balances_and_counters_isolated_from_all_other_modes():
    first, second = MonthlyDecisionJournal(lambda: NOW), MonthlyDecisionJournal(lambda: NOW)
    status = await first.create_session(2000)
    status.trades_today = 4
    entry = TradeJournalEntry(session_id=status.session_id, ticker="MSFT", side="long", setup_type="fixture", timestamp=NOW)
    await first.append_journal(entry)
    assert entry.scanner_context["mode"] == "monthly_historical"
    assert not second.entries and not second.sessions
    a, b = MonthlyHistoricalBroker(make_tape(), 2000, SCENARIOS["baseline"]), MonthlyHistoricalBroker(make_tape(), 2000, SCENARIOS["baseline"])
    a.account.cash = 1000
    assert a.account.mode.value == "monthly_historical_replay"
    assert b.account.cash == 2000 and not b.positions and not b.orders


@pytest.mark.asyncio
async def test_pause_resume_step_halt_and_crash_fail_closed(tmp_path):
    run = controller(tmp_path)
    await run.start(MonthlyRequest())
    run.record["state"] = "RUNNING"  # Control unit test; no data is made executable.
    await run.control("pause")
    assert run.record["state"] == "PAUSED"
    await run.step()
    assert run.record["state"] == "INCOMPLETE"  # Missing tape must halt even on explicit Tick.
    run.record["state"] = "RUNNING"
    await run.repository.save(run.record)
    restored = MonthlyHistoricalReplay(run.runtime, run.repository)
    await restored.initialize()
    assert restored.record["state"] == "INCOMPLETE" and restored._task is None
    run.record["state"] = "RUNNING"
    await run.control("halt")
    with pytest.raises(ValueError, match="not valid"):
        await run.control("resume")


@pytest.mark.asyncio
async def test_production_trader_and_risk_reused_without_learning(tmp_path):
    run = controller(tmp_path)
    run.runtime.alpha.features["FUTURE"] = {"price": 9999}
    run.runtime.alpha.last_assessments["FUTURE"] = "today's observation"
    run.runtime.alpha.ingest_news(event_id="future-news", symbols=["MSFT"], headline="Strong future earnings beat", summary="", source="fixture", timestamp=NOW + timedelta(days=60))
    await run.start(MonthlyRequest())
    run._tape = make_tape()
    run._build()
    _, _, _, trader, _, alpha = run._active
    assert type(trader) is AlphaProfitV4PaperTrader
    assert type(trader.risk) is AlphaProfitV4RiskManager
    assert not trader.auto_loop and trader.require_real_data
    assert not alpha.features and not alpha.last_assessments
    assert not alpha.catalysts and not alpha._seen_events
    assert run.runtime.alpha.catalysts["MSFT"] and "future-news" in run.runtime.alpha._seen_events
    assert run.runtime.alpha.features["FUTURE"]["price"] == 9999
    before = fingerprint(evidence_snapshot(alpha))
    alpha.record_offline_research(observation_id="future", fingerprint="fixture", strategy="fixture", outcome_r=10, mfe_r=10, mae_r=0, holding_minutes=5)
    alpha.record_shadow_outcome(observation_id="future", fingerprint="fixture", strategy="fixture", outcome_r=10)
    assert fingerprint(evidence_snapshot(alpha)) == before
    assert alpha is not run.runtime.alpha


@pytest.mark.asyncio
async def test_monthly_final_entry_gate_enforces_four_trades_even_if_config_is_six(tmp_path):
    run = controller(tmp_path)
    run.settings.nancy_max_trades_per_day = 6
    await run.start(MonthlyRequest())
    run._tape = make_tape()
    run._build()
    trader = run._active[3]
    trader.status.state = "running"
    trader.status.trades_today = 4
    proposal = SimpleNamespace(symbol="MSFT", direction=SignalDirection.LONG, quote=(await run._tape.get_quote("MSFT")).model_copy(update={"source": "alpaca"}), data_freshness=SimpleNamespace(stale=False), freshness_by_feed={}, bar_data_timestamp=NOW - timedelta(seconds=1))
    assert "Maximum trades/day reached" in trader._entry_rejections(proposal)


@pytest.mark.asyncio
async def test_reader_uses_only_data_get_raw_bars_and_all_pagination():
    calls = []
    def handler(request):
        calls.append(request)
        assert request.method == "GET" and request.url.host == "data.alpaca.markets"
        assert request.url.params["adjustment"] == "raw"
        token = request.url.params.get("page_token")
        return httpx.Response(200, json={"bars": [{"t": NOW.isoformat(), "c": 100}], "next_page_token": "page2" if not token else None})
    settings = Settings(_env_file=None, alpaca_paper_api_key="fixture", alpaca_paper_secret_key="fixture")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        rows = await AlpacaHistoricalReader(settings, client).rows("MSFT", "bars", NOW, NOW + timedelta(minutes=1))
    assert len(rows) == 2 and len(calls) == 2


@pytest.mark.asyncio
async def test_reader_missing_credentials_never_falls_back():
    reader = AlpacaHistoricalReader(Settings(_env_file=None))
    with pytest.raises(RuntimeError, match="no demo fallback"):
        await reader.rows("MSFT", "quotes", NOW, NOW + timedelta(minutes=1))


def test_naive_timestamp_rejected():
    with pytest.raises(ValueError, match="timezone"):
        HistoricalEvent(kind="trade", symbol="MSFT", timestamp=datetime(2026, 9, 1), available_at=NOW, payload={"price": 100})


@pytest.mark.asyncio
async def test_three_trade_winner_loser_expectancy_exactly_reconciles():
    broker = MonthlyHistoricalBroker(make_tape(), 2000, SCENARIOS["baseline"])
    for trade, exit_price in enumerate([116.2, 86.25, 86.25]):
        for side, price in [("buy", 100), ("sell", exit_price)]:
            broker.fills.append({"sequence": len(broker.fills), "symbol": "MSFT", "side": side, "qty": 1, "price": price, "fees": 0, "slippage": 0, "timestamp": (NOW + timedelta(minutes=trade * 10 + (side == "sell"))).isoformat()})
    broker.account.cash = 1988.70
    await broker.get_account()
    metrics = monthly_metrics(broker, [], [])
    assert metrics["total_trades"] == 3
    assert metrics["winning_trades"] == 1 and metrics["losing_trades"] == 2
    assert metrics["average_winner"] == pytest.approx(16.20)
    assert metrics["average_loser"] == pytest.approx(-13.75)
    assert metrics["expectancy"] == pytest.approx(-11.30 / 3)
    assert metrics["net_pnl"] == pytest.approx(-11.30)
    assert metrics["profit_factor"] == pytest.approx(16.20 / 27.50)
    assert metrics["reconciliation"]["reconciled"]
    broker.account.equity = 1999.09
    assert not monthly_metrics(broker, [], [])["reconciliation"]["reconciled"]
    assert all(t["quantity"] == 1 and t["remaining_qty"] == 0 for t in metrics["completed_trade_ledger"])


def test_basic_scanner_bootstrap_uses_fallback_clock_and_new_york_day(monkeypatch):
    from app.adapters.market_data.alpaca import AlpacaBasicProvider
    from app.services.alpha_calibration import CalibratedAlphaMarketScanner
    from app.services.alpha_discovery import DiscoveryAlphaMarketScanner
    from app.services.alpha_profit_v4 import build_v4_alpha_scanner

    settings = Settings(_env_file=None)
    alpha = AlphaProfitV4Brain(settings)
    provider = AlpacaBasicProvider(settings)
    assert not hasattr(provider, "current_time")
    scanner = build_v4_alpha_scanner(provider, settings, alpha)
    clock = datetime(2026, 9, 2, 1, tzinfo=UTC)  # Still September 1 in New York.
    monkeypatch.setattr("app.services.alpha_calibration.utc_now", lambda: clock)
    monkeypatch.setattr(CalibratedAlphaMarketScanner, "_profit_quality_pass", lambda *args: True)
    alpha.last_assessments["MSFT"] = SimpleNamespace(fingerprint="fixture")
    monkeypatch.setattr(alpha, "profile_for", lambda *args: SimpleNamespace(state="watch", executed_samples=0, sample_size=0, rank_score=0))
    monkeypatch.setattr(alpha, "rank_assessment", lambda *args: (.5, .2))
    monkeypatch.setattr(alpha, "position_fraction", lambda *args: .1)
    proposal = SimpleNamespace(symbol="MSFT", strategy="fixture", score=94, independent_confirmation_count=3, risk_meter=20, high_conviction_candidate=False, approval_reasons=[])
    assert DiscoveryAlphaMarketScanner._profit_quality_pass(scanner, proposal)
    assert scanner._bootstrap_authorization_day.isoformat() == "2026-09-01"


@pytest.mark.asyncio
async def test_standalone_probe_script_freeze_does_not_require_a_trading_runtime(tmp_path, monkeypatch):
    import runpy
    from pathlib import Path

    async def probe(*args):
        return {"status": "INCOMPLETE", "credentials_available": False, "coverage": []}
    monkeypatch.setattr(AlpacaHistoricalReader, "probe", probe)
    script = Path(__file__).resolve().parents[2] / "scripts" / "monthly_historical.py"
    await runpy.run_path(str(script))["main"](SimpleNamespace(month="2026-09", output=str(tmp_path), probe=True, symbols="SPY"))
    report = json.loads((tmp_path / "availability.json").read_text())
    assert report["status"] == "INCOMPLETE" and len(report["freeze"]["git_sha"]) == 40


@pytest.mark.asyncio
async def test_real_snapshot_feature_semantics_are_not_replaced_by_volume_estimates():
    tape = make_tape()
    tape.manifest["real_data"] = True
    with pytest.raises(HistoricalDataUnavailable, match="snapshot volume"):
        await tape.get_quote("MSFT")
    quote = tape._by_key[("MSFT", "quote")][-1]
    quote.payload.update(production_daily_volume=345678, production_previous_daily_volume=987654)
    current = await tape.get_quote("MSFT")
    assert current.volume == 345678 and current.avg_volume == 987654
    assert current.last == round((current.bid + current.ask) / 2, 4)
