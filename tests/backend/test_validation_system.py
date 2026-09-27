from datetime import UTC, date, datetime, timedelta

import pytest

from app.config import Settings
from app.domain.enums import (
    JournalDecision,
    ValidationPartition,
    ValidationRunMode,
    ValidationStatus,
)
from app.domain.schemas import (
    BasicVsFullMarketComparisonResult,
    BasicVsFullMarketValidationRequest,
    DataQualityReport,
    EquityCurvePoint,
    FrozenValidationConfig,
    TradeJournalEntry,
    ValidationRunRequest,
    WalkForwardValidationRequest,
)
from app.domain.validation import (
    BlindValidationEngine,
    DataQualityAuditor,
    LookAheadGuard,
    MarketRegimeClassifier,
    ValidationConfigFreezer,
    ValidationPerformanceAnalyzer,
)


class FakeValidationRepository:
    def __init__(self) -> None:
        self.validation_configs: dict[str, FrozenValidationConfig] = {}
        self.validation_runs = []
        self.walk_forward_runs = []
        self.comparisons: list[BasicVsFullMarketComparisonResult] = []
        self.replay_status = None
        self.replay_entries: list[TradeJournalEntry] = []
        self.replay_positions = []
        self.replay_curve: list[EquityCurvePoint] = []
        self.replay_reports = []
        self.run_number = 0

    async def save_validation_config(self, config):
        self.validation_configs[config.validation_config_id] = config
        return config

    async def next_validation_run_number(self):
        self.run_number += 1
        return self.run_number

    async def save_validation_run(self, result):
        self.validation_runs.append(result)
        return result

    async def list_validation_runs(self, limit=50):
        return self.validation_runs[-limit:]

    async def latest_validation_run(self):
        return self.validation_runs[-1] if self.validation_runs else None

    async def save_walk_forward_result(self, result):
        self.walk_forward_runs.append(result)
        return result

    async def save_market_data_comparison(self, result):
        self.comparisons.append(result)
        return result

    async def create_replay_session(self, config):
        from app.domain.enums import ReplaySessionState
        from app.domain.schemas import ReplayPracticeStatus

        self.replay_entries = []
        self.replay_positions = []
        self.replay_curve = []
        self.replay_reports = []
        self.replay_status = ReplayPracticeStatus(
            session_id=f"replay-{len(self.validation_runs)}-{self.run_number}",
            state=ReplaySessionState.RUNNING,
            replay_date=config.replay_date,
            speed=config.speed,
            starting_equity=config.starting_balance,
            current_equity=config.starting_balance,
        )
        return self.replay_status

    async def latest_replay_session(self):
        return self.replay_status

    async def update_replay_session(self, status):
        self.replay_status = status.model_copy(deep=True)

    async def append_replay_journal(self, entry):
        self.replay_entries.append(entry)
        return entry

    async def update_replay_journal(self, entry):
        self.replay_entries = [entry if item.id == entry.id else item for item in self.replay_entries]

    async def list_replay_journal(self, session_id=None, limit=100):
        return self.replay_entries[-limit:]

    async def upsert_replay_position(self, position, session_id):
        self.replay_positions = [item for item in self.replay_positions if item.id != position.id] + [position]

    async def close_replay_position(self, position):
        self.replay_positions = [item for item in self.replay_positions if item.id != position.id]

    async def replay_open_positions(self, session_id=None):
        return self.replay_positions

    async def append_replay_equity(self, session_id, point):
        self.replay_curve.append(point)

    async def replay_equity_curve(self, session_id=None, limit=250):
        return self.replay_curve[-limit:]

    async def save_replay_report(self, report):
        self.replay_reports.append(report)
        return report

    async def latest_replay_report(self, session_id=None):
        return self.replay_reports[-1] if self.replay_reports else None


def test_lookahead_guard_blocks_future_candles_and_news():
    guard = LookAheadGuard()
    clock = datetime(2026, 4, 15, 14, 17, tzinfo=UTC)

    with pytest.raises(ValueError):
        guard.assert_timestamp_available("bar", clock + timedelta(minutes=1), clock)

    with pytest.raises(ValueError):
        guard.assert_event_payloads_available(
            "news",
            [{"publication_timestamp": (clock + timedelta(seconds=1)).isoformat()}],
            clock,
        )


def test_frozen_config_is_reproducible_and_contains_risk_rules():
    settings = Settings()
    freezer = ValidationConfigFreezer(settings)

    first = freezer.freeze(starting_balance=2000, deterministic_seed=42, data_provider="basic")
    second = freezer.freeze(starting_balance=2000, deterministic_seed=42, data_provider="basic")

    assert first.validation_config_id == second.validation_config_id
    assert first.frozen is True
    assert first.risk_rules["daily_hard_loss_pct"] == settings.nancy_daily_hard_loss_pct
    assert first.trade_frequency_rules["max_trades_per_day"] == settings.nancy_max_trades_per_day
    assert first.raw_settings["nancy_normal_trades_per_day"] == 4
    assert first.raw_settings["nancy_max_trades_per_day"] == 6
    assert first.raw_settings["nancy_exceptional_trade_extension_enabled"] is True
    assert first.raw_settings["nancy_exceptional_min_expected_profit_usd"] == 500.0


def test_performance_metrics_profit_factor_expectancy_drawdown_and_outliers():
    analyzer = ValidationPerformanceAnalyzer()
    now = datetime(2026, 4, 15, 14, 0, tzinfo=UTC)
    journal = [
        TradeJournalEntry(ticker="AAPL", side="long", setup_type="momentum", decision=JournalDecision.EXITED, realized_pnl=120, opportunity_score=90, timestamp=now),
        TradeJournalEntry(ticker="MSFT", side="long", setup_type="breakout", decision=JournalDecision.EXITED, realized_pnl=-40, opportunity_score=80, timestamp=now + timedelta(minutes=5)),
        TradeJournalEntry(ticker="NVDA", side="long", setup_type="momentum", decision=JournalDecision.REJECTED, rejection_reasons=["Risk"]),
    ]
    curve = [
        EquityCurvePoint(timestamp=now, equity=2000),
        EquityCurvePoint(timestamp=now + timedelta(minutes=1), equity=1900),
        EquityCurvePoint(timestamp=now + timedelta(minutes=2), equity=2080),
    ]

    metrics = analyzer.metrics(journal, curve, 2000, 2080)
    outliers = analyzer.outliers(journal, threshold_pct=0.5)

    assert metrics.total_trades == 2
    assert metrics.profit_factor == 3.0
    assert metrics.expectancy_per_trade == 40
    assert metrics.maximum_drawdown == 100
    assert metrics.rejected_opportunities == 1
    assert outliers.highly_dependent is True
    assert outliers.without_top_1_winner == -40


def test_market_regime_classifier():
    class Bar:
        def __init__(self, close, high=None, low=None):
            self.close = close
            self.high = high or close
            self.low = low or close

    classifier = MarketRegimeClassifier()

    assert classifier.classify_bars([Bar(100), Bar(104)]) == "strong bullish"
    assert classifier.classify_bars([Bar(100, 103, 94), Bar(98, 102, 94)]) == "risk-off"


@pytest.mark.asyncio
async def test_blind_validation_compounds_account_and_labels_research_when_not_official():
    repository = FakeValidationRepository()
    engine = BlindValidationEngine(Settings(nancy_paper_slippage_bps=0), repository)

    result = await engine.run_blind_historical(
        ValidationRunRequest(
            start_date=date(2026, 3, 9),
            end_date=date(2026, 3, 10),
            starting_balance=2000,
            official=False,
            tick_minutes=60,
            max_sessions=2,
        )
    )

    assert result.status == ValidationStatus.RESEARCH_REPLAY_NOT_OFFICIAL
    assert len(result.daily_results) == 2
    assert result.daily_results[1].starting_balance == result.daily_results[0].ending_balance
    assert result.validation_config_id in repository.validation_configs


@pytest.mark.asyncio
async def test_official_blind_validation_with_basic_demo_data_is_invalid_not_official():
    repository = FakeValidationRepository()
    engine = BlindValidationEngine(Settings(nancy_paper_slippage_bps=0), repository)

    result = await engine.run_blind_historical(
        ValidationRunRequest(
            start_date=date(2026, 3, 9),
            end_date=date(2026, 3, 9),
            starting_balance=2000,
            official=True,
            tick_minutes=60,
            max_sessions=1,
        )
    )

    assert result.status == ValidationStatus.OFFICIAL_VALIDATION_INVALID
    assert result.data_quality.real_historical_data is False
    assert result.data_quality.metrics_reconciled is True
    assert any("real timestamped historical" in reason for reason in result.failure_reasons)
    assert any("pipeline validation" in note for note in result.data_quality.notes)


@pytest.mark.asyncio
async def test_final_holdout_uses_final_holdout_partition():
    repository = FakeValidationRepository()
    engine = BlindValidationEngine(Settings(nancy_paper_slippage_bps=0), repository)

    result = await engine.run_final_holdout(
        ValidationRunRequest(
            start_date=date(2026, 3, 9),
            end_date=date(2026, 3, 9),
            tick_minutes=60,
            max_sessions=1,
        )
    )

    assert result.mode == ValidationRunMode.FINAL_HOLDOUT
    assert result.partition == ValidationPartition.FINAL_HOLDOUT


@pytest.mark.asyncio
async def test_walk_forward_keeps_train_and_validation_separate():
    repository = FakeValidationRepository()
    engine = BlindValidationEngine(Settings(nancy_paper_slippage_bps=0), repository)

    result = await engine.run_walk_forward(
        WalkForwardValidationRequest(
            start_date=date(2026, 1, 1),
            end_date=date(2026, 5, 31),
            training_months=1,
            validation_months=1,
            tick_minutes=60,
            max_windows=1,
        )
    )

    assert result.windows
    assert result.windows[0].train_result.partition == ValidationPartition.TRAIN
    assert result.windows[0].validation_result.partition == ValidationPartition.VALIDATION


@pytest.mark.asyncio
async def test_basic_vs_full_market_comparison_does_not_assume_paid_feed_is_better():
    repository = FakeValidationRepository()
    engine = BlindValidationEngine(Settings(nancy_paper_slippage_bps=0), repository)

    result = await engine.run_basic_vs_full_market(
        BasicVsFullMarketValidationRequest(
            start_date=date(2026, 3, 9),
            end_date=date(2026, 3, 9),
            tick_minutes=60,
            max_sessions=1,
            estimated_subscription_cost=99,
        )
    )

    assert result.full_market_net_advantage <= result.pnl_delta
    assert "ADVANTAGE" in result.conclusion
    assert result.full_market_result.data_quality.substitutions_modeling


def test_data_quality_failure_marks_invalid():
    report = DataQualityAuditor().combine([DataQualityReport(future_leakage_events=1)])

    assert report.invalid is True

