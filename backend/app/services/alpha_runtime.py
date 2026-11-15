from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import MethodType
from typing import Any

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.services.after_hours_lab import AfterHoursAlphaLab
from app.services.alpha_discovery import install_dynamic_universe
from app.services.alpha_profit_v4 import (
    AlphaProfitV4Brain,
    AlphaProfitV4PaperTrader,
    AlphaProfitV4ReplayTrader,
    AlphaProfitV4RiskManager,
    build_v4_alpha_scanner,
)
from app.services.alpha_profit_v4_validation import AlphaProfitV4BlindValidationEngine


class ValidationResetBlocked(RuntimeError):
    """A new validation account must not discard an existing paper position."""

    def __init__(self, symbols: list[str]) -> None:
        super().__init__("Close remaining paper positions before resetting the validation account")
        self.payload: dict[str, object] = {
            "action": "paper_validation_blocked",
            "reason": str(self),
            "symbols": symbols,
        }


@asynccontextmanager
async def paper_validation_reset(runtime: Any):
    """Quiesce paper events and preserve any exposure while replacing a paper account.

    Both ordinary and Alpha validation must use the same lock and lifecycle protocol.
    A reset pauses the old account; liquidation remains an explicit operator action.
    """
    lock = getattr(runtime, "_paper_validation_reset_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        runtime._paper_validation_reset_lock = lock

    async with lock:
        brain = getattr(runtime, "realtime_brain", None)
        restart_brain = bool(brain is not None and getattr(brain, "_running", False))
        completed_or_blocked = False
        try:
            if brain is not None:
                await brain.stop()
                # Old-account alerts must not become new-account entry decisions.
                while True:
                    try:
                        brain.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    else:
                        brain.queue.task_done()
            await runtime.paper_session.shutdown()
            broker_positions = await runtime.broker.get_positions()
            symbols = sorted(
                set(runtime.paper_session.positions)
                | {position.symbol for position in broker_positions if position.qty != 0}
            )
            if symbols:
                completed_or_blocked = True
                raise ValidationResetBlocked(symbols)
            yield
            completed_or_blocked = True
        except ValidationResetBlocked:
            raise
        except BaseException:
            # A failed replacement must not leave a fresh autonomous loop running.
            await runtime.paper_session.shutdown()
            raise
        finally:
            if brain is not None:
                brain.paper_session = runtime.paper_session
                brain._original_tick = runtime.paper_session.tick
                brain._tick_wrapper_installed = False
                if restart_brain and completed_or_blocked:
                    try:
                        await brain.start()
                    except BaseException:
                        await brain.stop()
                        await runtime.paper_session.shutdown()
                        raise


async def install_alpha_runtime(runtime: Any, settings: Settings) -> None:
    """Install Alpha Profit V4 while preserving Nancy's hard portfolio-risk authority."""
    if getattr(runtime, "alpha_installed", False):
        return

    if isinstance(runtime.market_data, AlpacaBasicProvider):
        install_dynamic_universe(runtime.market_data, settings)

    paper_alpha = AlphaProfitV4Brain(settings)
    replay_alpha = AlphaProfitV4Brain(settings)
    history = await runtime.repository.list_journal(
        None,
        limit=int(getattr(settings, "nancy_alpha_learning_history_limit", 5000)),
    )
    paper_alpha.learn(history)

    runtime.alpha = paper_alpha
    runtime.replay_alpha = replay_alpha
    runtime.risk = AlphaProfitV4RiskManager(settings, paper_alpha)
    runtime.validation = AlphaProfitV4BlindValidationEngine(settings, runtime.repository)
    runtime.scanner = build_v4_alpha_scanner(runtime.market_data, settings, paper_alpha)
    runtime.paper_session = AlphaProfitV4PaperTrader(
        settings=settings,
        broker=runtime.broker,
        market_data=runtime.market_data,
        scanner=runtime.scanner,
        risk=runtime.risk,
        execution=runtime.execution,
        repository=runtime.repository,
        analytics=runtime.analytics,
        alpha=paper_alpha,
    )
    runtime.replay_session = AlphaProfitV4ReplayTrader(
        settings=settings,
        risk=AlphaProfitV4RiskManager(settings, replay_alpha),
        execution=runtime.execution,
        repository=runtime.repository,
        alpha=replay_alpha,
    )
    runtime.after_hours_lab = AfterHoursAlphaLab(
        settings=settings,
        runtime=runtime,
        alpha=paper_alpha,
    )

    original_activate_full = runtime.activate_full_market
    original_set_basic = runtime.set_basic_market_data

    async def activate_full_market_alpha(self):
        capability = await original_activate_full()
        if capability.full_market_scanner:
            if isinstance(self.market_data, AlpacaBasicProvider):
                install_dynamic_universe(self.market_data, self.settings)
            self.scanner = build_v4_alpha_scanner(
                self.market_data,
                self.settings,
                self.alpha,
            )
            self.paper_session.market_data = self.market_data
            self.paper_session.scanner = self.scanner
        return capability

    async def set_basic_market_data_alpha(self):
        capability = await original_set_basic()
        if isinstance(self.market_data, AlpacaBasicProvider):
            install_dynamic_universe(self.market_data, self.settings)
        self.scanner = build_v4_alpha_scanner(
            self.market_data,
            self.settings,
            self.alpha,
        )
        self.paper_session.market_data = self.market_data
        self.paper_session.scanner = self.scanner
        return capability

    async def alpha_status(self):
        account = await self.broker.get_account()
        calibration = getattr(self.scanner, "calibration_status", None)
        after_hours = getattr(self, "after_hours_lab", None)
        return {
            "model_version": "alpha-profit-v4",
            "paper": self.alpha.status(account),
            "calibration": calibration() if callable(calibration) else {},
            "replay": self.replay_alpha.status(),
            "validation": getattr(self.validation, "last_alpha_status", {}),
            "after_hours": after_hours.status() if after_hours is not None else {},
            "live_trading_enabled": self.settings.nancy_live_trading_enabled,
            "profit_objective_policy": {
                "weekly_usd": self.settings.nancy_weekly_profit_objective_usd,
                "monthly_usd": self.settings.nancy_monthly_profit_objective_usd,
                "upside_cap_usd": None,
                "policy": (
                    "maximize qualified after-cost profit aggressively; never force trades, "
                    "borrow edge from offline research, or expand hard risk to catch up"
                ),
            },
        }

    async def start_paper_validation_alpha(self, starting_balance: float = 2000.0):
        return await start_alpha_paper_validation(self, starting_balance)

    runtime.activate_full_market = MethodType(activate_full_market_alpha, runtime)
    runtime.set_basic_market_data = MethodType(set_basic_market_data_alpha, runtime)
    runtime.alpha_status = MethodType(alpha_status, runtime)
    runtime.start_paper_validation = MethodType(start_paper_validation_alpha, runtime)
    runtime.alpha_installed = True


async def start_alpha_paper_validation(
    runtime: Any,
    starting_balance: float = 2000.0,
) -> dict[str, object]:
    """Keep Alpha Profit V4 active during real-time paper validation."""
    try:
        async with paper_validation_reset(runtime):
            return await _start_alpha_paper_validation(runtime, starting_balance)
    except ValidationResetBlocked as exc:
        return exc.payload


async def _start_alpha_paper_validation(
    runtime: Any, starting_balance: float
) -> dict[str, object]:
    config = runtime.validation.config_freezer.freeze(
        starting_balance=starting_balance,
        deterministic_seed=42,
        data_provider="real_time_paper_alpha_profit_v4",
    )
    await runtime.repository.save_validation_config(config)
    runtime.broker = PaperBroker(
        starting_equity=starting_balance,
        slippage_bps=runtime.settings.nancy_paper_slippage_bps,
        stale_after_seconds=runtime.settings.nancy_paper_stale_quote_seconds,
    )
    runtime.risk = AlphaProfitV4RiskManager(runtime.settings, runtime.alpha)
    runtime.paper_session = AlphaProfitV4PaperTrader(
        settings=runtime.settings,
        broker=runtime.broker,
        market_data=runtime.market_data,
        scanner=runtime.scanner,
        risk=runtime.risk,
        execution=runtime.execution,
        repository=runtime.repository,
        analytics=runtime.analytics,
        alpha=runtime.alpha,
    )
    status = await runtime.paper_session.start()
    payload = {
        "status": "TESTING",
        "validation_config_id": config.validation_config_id,
        "paper_session_id": status.session_id,
        "starting_balance": starting_balance,
        "requirements": {
            "trading_days": "30-60",
            "minimum_completed_trades": runtime.settings.nancy_alpha_promotion_min_executed_trades,
            "manual_trade_selection_allowed": False,
            "live_trading_enabled": False,
            "alpha_profit_v4_enabled": True,
            "champion_challenger_enabled": True,
            "mfe_mae_exit_learning_enabled": True,
            "setup_specific_entry_quality_enabled": True,
            "enhanced_catalyst_classification_enabled": True,
            "adaptive_champion_trade_frequency_enabled": True,
            "after_hours_research_enabled": runtime.settings.nancy_v4_after_hours_enabled,
            "offline_research_can_promote_champion_alone": False,
            "dynamic_universe_enabled": isinstance(runtime.market_data, AlpacaBasicProvider),
            "monthly_profit_objective_usd": runtime.settings.nancy_monthly_profit_objective_usd,
            "weekly_profit_objective_usd": runtime.settings.nancy_weekly_profit_objective_usd,
            "profit_objective_is_guarantee": False,
        },
    }
    saved = await runtime.repository.save_paper_validation(
        config.validation_config_id,
        status.session_id,
        payload,
    )
    return {
        "action": "alpha_profit_v4_paper_validation_started",
        "paper_status": status.model_dump(mode="json"),
        **saved,
    }
