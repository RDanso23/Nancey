from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from app.config import Settings
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.schemas import ValidationRunRequest, ValidationRunResult
from app.persistence.journal import JournalRepository
from app.services.alpha_profit_v4 import (
    AlphaProfitV4Brain,
    AlphaProfitV4ReplayTrader,
    AlphaProfitV4RiskManager,
)
from app.services.alpha_validation import AlphaBlindValidationEngine
from app.services.replay_session import ReplayPracticeTrader


class WalkForwardAlphaProfitV4Brain(AlphaProfitV4Brain):
    """V4 learner that can be frozen before a true out-of-sample holdout."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.learning_frozen = False

    def freeze_learning(self) -> None:
        self.learning_frozen = True

    def resume_learning(self) -> None:
        self.learning_frozen = False

    def record_trade(self, entry) -> None:
        if not self.learning_frozen:
            super().record_trade(entry)

    def record_shadow_outcome(self, **kwargs) -> bool:
        if self.learning_frozen:
            return False
        return super().record_shadow_outcome(**kwargs)

    def record_shadow_outcome_extended(self, **kwargs) -> bool:
        if self.learning_frozen:
            return False
        return super().record_shadow_outcome_extended(**kwargs)

    def record_offline_research(self, **kwargs) -> bool:
        if self.learning_frozen:
            return False
        return super().record_offline_research(**kwargs)

    def status(self, account: Any | None = None) -> dict[str, Any]:
        payload = super().status(account)
        payload.setdefault("v4", {})["learning_frozen"] = self.learning_frozen
        return payload



class SequentialAlphaProfitV4ReplayTrader(AlphaProfitV4ReplayTrader):
    """Preserve only past-session V4 learning during chronological validation."""

    async def start(self, config):
        # Bypass AlphaReplayTrader.start(), which resets learning each session.
        # The validation engine owns one fresh brain for this complete run.
        return await ReplayPracticeTrader.start(self, config)


class AlphaProfitV4BlindValidationEngine(AlphaBlindValidationEngine):
    """Chronological V4 validation using the exact V4 scanner/trader/risk path."""

    def __init__(self, settings: Settings, repository: JournalRepository) -> None:
        super().__init__(settings, repository)
        self.shared_alpha = WalkForwardAlphaProfitV4Brain(settings)

    def reset_learning(self) -> None:
        self.shared_alpha = WalkForwardAlphaProfitV4Brain(self.settings)

    def _build_alpha(self):
        return self.shared_alpha

    def _build_trader(self, alpha):
        return SequentialAlphaProfitV4ReplayTrader(
            settings=self.settings,
            risk=AlphaProfitV4RiskManager(self.settings, alpha),
            execution=ExecutionIntelligenceEngine(),
            repository=self.repository,
            auto_loop=False,
            alpha=alpha,
        )

    def _data_provider_label(self, request: ValidationRunRequest) -> str:
        return "alpha_profit_v4_cost_adjusted_entry_quality"

    def _validation_note(self) -> str:
        return (
            "Alpha Profit V4 replay uses V3 discovery plus setup-specific entry quality, "
            "enhanced public catalyst classification, aggressive evidence-based champion sizing, "
            "and adaptive champion trade frequency. After-hours completed-bar research remains "
            "advisory and cannot independently create champion status."
        )


@dataclass(slots=True)
class V4WalkForwardHoldoutResult:
    training: ValidationRunResult
    holdout: ValidationRunResult
    training_alpha_status: dict[str, Any]
    holdout_alpha_status: dict[str, Any]

    def summary(self) -> dict[str, Any]:
        train = self.training.metrics
        holdout = self.holdout.metrics
        return {
            "model_version": "alpha-profit-v4",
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
                "learning_frozen": self.holdout_alpha_status.get("v4", {}).get(
                    "learning_frozen"
                ),
            },
            "real_historical_data": self.holdout.data_quality.real_historical_data,
            "metrics_reconciled": self.holdout.data_quality.metrics_reconciled,
            "data_gaps": self.holdout.data_quality.data_gaps,
            "policy": (
                "$1,000+/month is an aggressive stretch target, not a guaranteed floor; "
                "V4 may remain flat when no validated positive edge exists"
            ),
        }


async def run_frozen_v4_holdout(
    *,
    settings: Settings,
    repository: JournalRepository,
    training_start: date,
    training_end: date,
    holdout_start: date,
    holdout_end: date,
    starting_balance: float = 2000.0,
    tick_minutes: int = 15,
) -> V4WalkForwardHoldoutResult:
    if training_end >= holdout_start:
        raise ValueError("Training period must end before the frozen holdout starts")

    engine = AlphaProfitV4BlindValidationEngine(settings, repository)
    engine.reset_learning()
    training = await engine.run_blind_historical(
        ValidationRunRequest(
            start_date=training_start,
            end_date=training_end,
            starting_balance=starting_balance,
            official=False,
            tick_minutes=tick_minutes,
            label="Alpha Profit V4 walk-forward training",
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
            label="Alpha Profit V4 frozen untouched holdout",
        )
    )
    holdout_status = engine.shared_alpha.status()
    return V4WalkForwardHoldoutResult(
        training=training,
        holdout=holdout,
        training_alpha_status=training_status,
        holdout_alpha_status=holdout_status,
    )
