import asyncio

import pytest
import pytest_asyncio

from app.config import Settings
from app.domain.enums import OrderSide, OrderStatus, OrderType, PaperSessionState
from app.domain.schemas import ManagedPosition, Order, Quote
from app.services.alpha_profit_v4 import AlphaProfitV4PaperTrader
from app.services.alpha_runtime import (
    install_alpha_runtime,
    start_alpha_paper_validation,
)
from app.services.realtime_event_brain import RealtimeEventBrain
from app.services.trading_engine import NancyRuntime


@pytest_asyncio.fixture
async def alpha_runtime(isolated_database):
    settings = Settings(
        alpaca_paper_api_key=None,
        alpaca_paper_secret_key=None,
        nancy_paper_loop_interval_seconds=999,
        nancy_v4_after_hours_enabled=False,
    )
    runtime = NancyRuntime(settings)
    await install_alpha_runtime(runtime, settings)
    try:
        yield runtime
    finally:
        if getattr(runtime, "realtime_brain", None) is not None:
            await runtime.realtime_brain.stop()
        await runtime.shutdown()


def attach_running_event_brain(runtime, monkeypatch):
    """Exercise the real tick wrapper without opening a market-data connection."""
    brain = RealtimeEventBrain(runtime.settings, runtime.market_data, runtime.paper_session)

    async def start_without_network():
        brain._install_serialized_tick()
        brain._running = True
        return True

    monkeypatch.setattr(brain, "start", start_without_network)
    brain._install_serialized_tick()
    brain._running = True
    runtime.realtime_brain = brain
    return brain


@pytest.mark.asyncio
@pytest.mark.parametrize("alpha_path", [True, False])
async def test_validation_reset_preserves_residual_exposure(alpha_runtime, alpha_path):
    runtime = alpha_runtime
    old_session, old_broker = runtime.paper_session, runtime.broker
    old_session.status.state = PaperSessionState.RUNNING
    old_broker.set_quote(
        Quote(symbol="NVDA", bid=99.98, ask=100.02, last=100, volume=1_000_000, avg_volume=500_000)
    )
    filled = await old_broker.submit_order(
        Order(symbol="NVDA", side=OrderSide.BUY, qty=2, order_type=OrderType.MARKET)
    )
    assert filled.status == OrderStatus.FILLED
    old_broker.set_market_open(False)
    account_before = await old_broker.get_account()

    if alpha_path:
        result = await start_alpha_paper_validation(runtime, 5000)
    else:
        result = await NancyRuntime.start_paper_validation(runtime, 5000)

    assert result["action"] == "paper_validation_blocked"
    assert result["symbols"] == ["NVDA"]
    assert runtime.broker is old_broker
    assert runtime.paper_session is old_session
    assert old_session.status.state == PaperSessionState.PAUSED
    account_after = await old_broker.get_account()
    assert account_after.cash == account_before.cash
    assert account_after.equity == account_before.equity
    assert (await old_broker.get_positions())[0].qty == 2
    assert len(await old_broker.get_orders()) == 1


@pytest.mark.asyncio
async def test_validation_reset_preserves_managed_position_pending_reconciliation(alpha_runtime):
    runtime = alpha_runtime
    old_session, old_broker = runtime.paper_session, runtime.broker
    old_session.positions["NVDA"] = ManagedPosition(
        journal_id="pending-reconciliation",
        symbol="NVDA",
        qty=2,
        entry_price=100,
        current_price=100,
        stop_price=98,
        initial_stop_price=98,
        target_price=106,
        trailing_stop_price=98,
        high_water_mark=100,
        low_water_mark=100,
        setup_type="breakout",
    )

    result = await start_alpha_paper_validation(runtime, 5000)

    assert result["action"] == "paper_validation_blocked"
    assert result["symbols"] == ["NVDA"]
    assert runtime.paper_session is old_session
    assert runtime.broker is old_broker
    assert old_session.positions["NVDA"].qty == 2


@pytest.mark.asyncio
async def test_alpha_validation_reset_rebinds_realtime_and_discards_old_alerts(
    alpha_runtime, monkeypatch
):
    runtime = alpha_runtime
    old_session = runtime.paper_session
    await old_session.start()
    brain = attach_running_event_brain(runtime, monkeypatch)
    brain.queue.put_nowait({"symbol": "NVDA", "reason": "old-account-alert"})

    result = await start_alpha_paper_validation(runtime, 3000)

    assert result["action"] == "alpha_profit_v4_paper_validation_started"
    assert runtime.paper_session is not old_session
    assert old_session._task is None
    assert brain.paper_session is runtime.paper_session
    assert brain._original_tick.__self__ is runtime.paper_session
    assert brain._tick_wrapper_installed
    assert brain._running
    assert brain.queue.empty()
    await asyncio.wait_for(brain.queue.join(), timeout=1)
    assert (await runtime.broker.get_account()).cash == 3000

    async def check_new_tick():
        return {"serialized": brain._tick_lock.locked()}

    brain._original_tick = check_new_tick
    assert await runtime.paper_session.tick() == {"serialized": True}


@pytest.mark.asyncio
async def test_failed_validation_reset_stops_new_loop_and_realtime(alpha_runtime, monkeypatch):
    runtime = alpha_runtime
    old_session = runtime.paper_session
    brain = attach_running_event_brain(runtime, monkeypatch)
    original_start = AlphaProfitV4PaperTrader.start

    async def fail_after_start(self):
        await original_start(self)
        raise RuntimeError("validation startup failed")

    monkeypatch.setattr(AlphaProfitV4PaperTrader, "start", fail_after_start)

    with pytest.raises(RuntimeError, match="validation startup failed"):
        await start_alpha_paper_validation(runtime, 3000)

    assert old_session._task is None
    assert runtime.paper_session._task is None
    assert runtime.paper_session.status.state == PaperSessionState.PAUSED
    assert brain.paper_session is runtime.paper_session
    assert brain._original_tick.__self__ is runtime.paper_session
    assert not brain._running
    assert not brain._tick_wrapper_installed


@pytest.mark.asyncio
async def test_concurrent_validation_resets_leave_only_current_session_running(alpha_runtime):
    runtime = alpha_runtime
    sessions = []
    original_start = AlphaProfitV4PaperTrader.start

    async def record_start(self):
        sessions.append(self)
        return await original_start(self)

    from unittest.mock import patch

    with patch.object(AlphaProfitV4PaperTrader, "start", record_start):
        first, second = await asyncio.gather(
            start_alpha_paper_validation(runtime, 3000),
            start_alpha_paper_validation(runtime, 4000),
        )

    assert first["paper_session_id"] != second["paper_session_id"]
    assert len(sessions) == 2
    assert sessions[0]._task is None
    assert runtime.paper_session is sessions[1]
    assert (await runtime.broker.get_account()).cash == 4000
