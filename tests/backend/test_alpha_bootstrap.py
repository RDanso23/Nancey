from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.services.alpha_discovery import (
    DiscoveryAlphaBrain,
    DiscoveryBootstrapEntryMixin,
)


class FakeEntryBase:
    async def _consider_entry(self, opportunity):
        return {
            "action": self.next_action,
            "symbol": opportunity.symbol,
        }

    async def _journal_rejection(self, opportunity, reasons):
        self.rejections.append((opportunity.symbol, list(reasons)))


class FakeBootstrapTrader(DiscoveryBootstrapEntryMixin, FakeEntryBase):
    def __init__(self):
        self.settings = Settings(
            nancy_alpha_discovery_bootstrap_max_trades_per_day=1,
        )
        self.status = SimpleNamespace(
            simulated_clock=datetime(2026, 8, 19, 16, 0, tzinfo=UTC)
        )
        self.next_action = "entered"
        self.rejections = []


def bootstrap_opportunity(symbol="NVDA"):
    return SimpleNamespace(
        symbol=symbol,
        approval_reasons=[
            "cold_start_exploration: calibration passed; executed_samples=0; bootstrap size cap=8%"
        ],
    )


@pytest.mark.asyncio
async def test_bootstrap_daily_cap_counts_only_actual_entries():
    trader = FakeBootstrapTrader()

    first = await trader._consider_entry(bootstrap_opportunity("NVDA"))
    second = await trader._consider_entry(bootstrap_opportunity("AMD"))

    assert first["action"] == "entered"
    assert second["action"] == "rejected"
    assert trader._bootstrap_trades_today == 1
    assert trader.rejections


@pytest.mark.asyncio
async def test_failed_bootstrap_attempt_does_not_consume_daily_slot():
    trader = FakeBootstrapTrader()
    trader.next_action = "rejected"

    first = await trader._consider_entry(bootstrap_opportunity("NVDA"))

    assert first["action"] == "rejected"
    assert int(getattr(trader, "_bootstrap_trades_today", 0)) == 0

    trader.next_action = "entered"
    second = await trader._consider_entry(bootstrap_opportunity("AMD"))

    assert second["action"] == "entered"
    assert trader._bootstrap_trades_today == 1


@pytest.mark.asyncio
async def test_bootstrap_entry_cap_resets_next_session_day():
    trader = FakeBootstrapTrader()

    await trader._consider_entry(bootstrap_opportunity("NVDA"))
    trader.status.simulated_clock = datetime(2026, 8, 20, 16, 0, tzinfo=UTC)
    second = await trader._consider_entry(bootstrap_opportunity("AMD"))

    assert second["action"] == "entered"
    assert trader._bootstrap_trades_today == 1


def test_exact_setup_executed_samples_do_not_inherit_strategy_fallback():
    brain = DiscoveryAlphaBrain(Settings())
    for _ in range(3):
        brain._record_discovery(
            fingerprint="old-setup",
            strategy="breakout",
            outcome_r=0.3,
            mfe_r=1.2,
            mae_r=-0.2,
            weight=4.0,
            executed=True,
        )

    fallback = brain.profile_for("brand-new-setup", "breakout")

    assert fallback.executed_samples == 3
    assert brain.executed_samples_for_fingerprint("brand-new-setup") == 0
    assert brain.executed_samples_for_fingerprint("old-setup") == 3
