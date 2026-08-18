from __future__ import annotations

from types import MethodType
from typing import Any

from app.adapters.broker.paper import PaperBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.services.alpha_discovery import (
    DiscoveryAlphaBrain,
    DiscoveryAlphaPaperTrader,
    DiscoveryAlphaReplayTrader,
    DiscoveryRiskManager,
    build_discovery_alpha_scanner,
    install_dynamic_universe,
)
from app.services.alpha_discovery_validation import DiscoveryAlphaBlindValidationEngine


async def install_alpha_runtime(runtime: Any, settings: Settings) -> None:
    """Install Alpha Discovery V3 without relaxing any hard portfolio-risk control."""
    if getattr(runtime, "alpha_installed", False):
        return

    if isinstance(runtime.market_data, AlpacaBasicProvider):
        install_dynamic_universe(runtime.market_data, settings)

    paper_alpha = DiscoveryAlphaBrain(settings)
    replay_alpha = DiscoveryAlphaBrain(settings)
    history = await runtime.repository.list_journal(
        None,
        limit=int(getattr(settings, "nancy_alpha_learning_history_limit", 5000)),
    )
    paper_alpha.learn(history)

    runtime.alpha = paper_alpha
    runtime.replay_alpha = replay_alpha
    runtime.risk = DiscoveryRiskManager(settings)
    runtime.validation = DiscoveryAlphaBlindValidationEngine(settings, runtime.repository)
    runtime.scanner = build_discovery_alpha_scanner(runtime.market_data, settings, paper_alpha)
    runtime.paper_session = DiscoveryAlphaPaperTrader(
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
    runtime.replay_session = DiscoveryAlphaReplayTrader(
        settings=settings,
        risk=runtime.risk,
        execution=runtime.execution,
        repository=runtime.repository,
        alpha=replay_alpha,
    )

    original_activate_full = runtime.activate_full_market
    original_set_basic = runtime.set_basic_market_data

    async def activate_full_market_alpha(self):
        capability = await original_activate_full()
        if capability.full_market_scanner:
            if isinstance(self.market_data, AlpacaBasicProvider):
                install_dynamic_universe(self.market_data, self.settings)
            self.scanner = build_discovery_alpha_scanner(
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
        self.scanner = build_discovery_alpha_scanner(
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
        return {
            "paper": self.alpha.status(account),
            "calibration": calibration() if callable(calibration) else {},
            "replay": self.replay_alpha.status(),
            "validation": getattr(self.validation, "last_alpha_status", {}),
            "live_trading_enabled": self.settings.nancy_live_trading_enabled,
            "profit_objective_policy": {
                "weekly_usd": self.settings.nancy_weekly_profit_objective_usd,
                "monthly_usd": self.settings.nancy_monthly_profit_objective_usd,
                "upside_cap_usd": None,
                "policy": (
                    "aggressive positive-edge optimization; never force trades, leverage, "
                    "or hard-risk expansion to catch up"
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
    """Keep Discovery V3 active during the 30-60 day paper-validation workflow."""
    await runtime.paper_session.stop(generate_report=False)
    config = runtime.validation.config_freezer.freeze(
        starting_balance=starting_balance,
        deterministic_seed=42,
        data_provider="real_time_paper_alpha_discovery_v3",
    )
    await runtime.repository.save_validation_config(config)
    runtime.broker = PaperBroker(
        starting_equity=starting_balance,
        slippage_bps=runtime.settings.nancy_paper_slippage_bps,
        stale_after_seconds=runtime.settings.nancy_paper_stale_quote_seconds,
    )
    runtime.paper_session = DiscoveryAlphaPaperTrader(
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
            "minimum_completed_trades": runtime.settings.nancy_alpha_promotion_min_executed_trades
            if hasattr(runtime.settings, "nancy_alpha_promotion_min_executed_trades")
            else 100,
            "manual_trade_selection_allowed": False,
            "live_trading_enabled": False,
            "alpha_brain_enabled": True,
            "alpha_discovery_v3_enabled": True,
            "champion_challenger_enabled": True,
            "mfe_mae_exit_learning_enabled": True,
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
        "action": "alpha_discovery_v3_paper_validation_started",
        "paper_status": status.model_dump(mode="json"),
        **saved,
    }