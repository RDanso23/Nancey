from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from app.config import Settings
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.schemas import ValidationRunRequest, ValidationRunResult
from app.persistence.journal import JournalRepository
from app.services.alpha_discovery import (
    DiscoveryAlphaBrain,
    DiscoveryRiskManager,
    SequentialDiscoveryAlphaReplayTrader,
)
from app.services.alpha_validation import AlphaBlindValidationEngine


class WalkForwardDiscoveryAlphaBrain(DiscoveryAlphaBrain):
    """Discovery brain that can freeze all learning before an untouched holdout."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.learning_frozen = False

    def freeze_learning(self) -> None:
        self.learning_frozen = True

    def resume_learning(self) -> None:
        self.learning_frozen = False

    def record_trade(self, entry) -> None:
        if self.learning_frozen:
            return
        super().record_trade(entry)

    def record_shadow_outcome(self, **kwargs) -> bool:
        if self.learning_frozen:
            return False
        return super().record_shadow_outcome(**kwargs)

    def record_shadow_outcome_extended(self, **kwargs) -> bool:
        if self.learning_frozen:
            return False
        return super().record_shadow_outcome_extended(**kwargs)

    def status(self, account: Any | None = None) -> dict[str, Any]:
        payload = super().status(account)
        payload.setdefault("discovery", {})["learning_frozen"] = self.learning_frozen
        return payload


class DiscoveryAlphaBlindValidationEngine(AlphaBlindValidationEngine):
    """Chronological V3 validation using the exact Discovery scanner/trader path."""

    def __init__(self, settings: Settings, repository: JournalRepository) -> None:
        super().__init__(settings, repository)
        self.shared_alpha = WalkForwardDiscoveryAlphaBrain(settings)

    def reset_learning(self) -> None:
        self.shared_alpha = WalkForwardDiscoveryAlphaBrain(self.settings)

    def _build_alpha(self):
        return self.shared_alpha

    def _build_trader(self, alpha):
        return SequentialDiscoveryAlphaReplayTrader(
            settings=self.settings,
            risk=DiscoveryRiskManager(self.settings),
            execution=ExecutionIntelligenceEngine(),
            repository=self.repository,
            auto_loop=False,
            alpha=alpha,
        )

    def _data_provider_label(self, request: ValidationRunRequest) -> str:
        return "alpha_discovery_v3_expanded_universe_past_only_news"

    def _validation_note(self) -> str:
        return (
            "Alpha Discovery V3 replay uses the expanded liquid universe, transaction-cost-aware "
            "probability ranking, champion/challenger setup mining, MFE/MAE exit learning, "
            "edge-based size caps, and past-only Alpaca historical news when available. "
            "No future article timestamp is exposed before simulated time reaches it."
        )


@dataclass(slots=True)
class WalkForwardHoldoutResult:
    training: ValidationRunResult
    holdout: ValidationRunResult
    training_alpha_status: dict[str, Any]
    holdout_alpha_status: dict[str, Any]

    def summary(self) -> dict[str, Any]:
        train = self.training.metrics
        holdout = self.holdout.metrics
        discovery = self.holdout_alpha_status.get("discovery", {})
        return {
            "model_version": "alpha-discovery-v3",
            "policy": (
                "$1,000/month and $250/week are aggressive stretch objectives; "
                "there is no upside cap, but Nancy never forces a trade or relaxes hard risk"
            ),
            "training": {
                "start_date": self.training.start_date.isoformat(),
                "end_date": self.training.end_date.isoformat(),
                "net_pnl": train.net_pnl,
                "trades": train.total_trades,
                "expectancy_per_trade": train.expectancy_per_trade,
                "profit_factor": train.profit_factor,
                "max_drawdown": train.maximum_drawdown,
            },
            "frozen_holdout": {
                "start_date": self.holdout.start_date.isoformat(),
                "end_date": self.holdout.end_date.isoformat(),
                "net_pnl": holdout.net_pnl,
                "trades": holdout.total_trades,
                "expectancy_per_trade": holdout.expectancy_per_trade,
                "profit_factor": holdout.profit_factor,
                "win_rate": holdout.win_rate,
                "max_drawdown": holdout.maximum_drawdown,
                "learning_frozen": discovery.get("learning_frozen"),
                "promotion_gate": discovery.get("promotion_gate"),
            },
            "real_historical_data": self.holdout.data_quality.real_historical_data,
            "metrics_reconciled": self.holdout.data_quality.metrics_reconciled,
            "data_gaps": self.holdout.data_quality.data_gaps,
        }


async def run_frozen_walk_forward_holdout(
    *,
    settings: Settings,
    repository: JournalRepository,
    training_start: date,
    training_end: date,
    holdout_start: date,
    holdout_end: date,
    starting_balance: float = 2000.0,
    tick_minutes: int = 15,
) -> WalkForwardHoldoutResult:
    """Train only on earlier dates, freeze every learner, then judge a later holdout.

    This deliberately prevents executed trades, shadow outcomes, setup promotions and exit
    estimates from adapting to the holdout being scored. It is a research validator, not a
    promise of future profit.
    """

    if training_end >= holdout_start:
        raise ValueError("Training period must end before the frozen holdout starts")

    engine = DiscoveryAlphaBlindValidationEngine(settings, repository)
    engine.reset_learning()
    training = await engine.run_blind_historical(
        ValidationRunRequest(
            start_date=training_start,
            end_date=training_end,
            starting_balance=starting_balance,
            official=False,
            tick_minutes=tick_minutes,
            label="Alpha Discovery V3 walk-forward training",
        )
    )
    training_status = engine.shared_alpha.status()
    engine.shared_alpha.freeze_learning()
    holdout = await engine.run_blind_historical(
        ValidationRunRequest(
            start_date=holdout_start,
            end_date=holdout_end,
            starting_balance=starting_balance,
            official=False,
            tick_minutes=tick_minutes,
            label="Alpha Discovery V3 frozen untouched holdout",
        )
    )
    holdout_status = engine.shared_alpha.status()
    return WalkForwardHoldoutResult(
        training=training,
        holdout=holdout,
        training_alpha_status=training_status,
        holdout_alpha_status=holdout_status,
    )
