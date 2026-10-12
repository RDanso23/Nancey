from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from app.domain.enums import (
    AssetClass,
    DecisionReasonCode,
    DrawdownMode,
    EngineState,
    ExecutionDecision,
    FeedType,
    InformationStatus,
    JournalDecision,
    MarketDataMode,
    MarketSession,
    NancyState,
    OpportunityLifecycleState,
    OrderSide,
    OrderStatus,
    OrderType,
    PaperSessionState,
    ReplaySessionState,
    ReplaySpeed,
    RiskLevel,
    SignalDirection,
    SignalFamily,
    TradingMode,
    ValidationPartition,
    ValidationRunMode,
    ValidationStatus,
)


def utc_now() -> datetime:
    return datetime.now(tz=UTC)


class AccountSnapshot(BaseModel):
    account_id: str = "paper-account"
    mode: TradingMode = TradingMode.PAPER
    equity: float = 2000.0
    buying_power: float = 2000.0
    cash: float = 2000.0
    day_pnl: float = 0.0
    week_pnl: float = 0.0
    month_pnl: float = 0.0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    open_pl: float = 0.0
    current_drawdown: float = 0.0
    max_drawdown: float = 0.0
    currency: str = "USD"
    pattern_day_trader: bool = False
    margin_enabled: bool = False
    updated_at: datetime = Field(default_factory=utc_now)


class Position(BaseModel):
    symbol: str
    asset_class: AssetClass = AssetClass.STOCK
    qty: float
    avg_entry_price: float
    market_price: float
    unrealized_pnl: float = 0.0
    sector: str | None = None
    opened_at: datetime = Field(default_factory=utc_now)
    stop_price: float | None = None
    target_price: float | None = None
    trailing_stop_price: float | None = None
    high_water_mark: float | None = None
    low_water_mark: float | None = None
    current_management_action: str = "monitor"
    high_conviction: bool = False
    setup_type: str | None = None
    journal_id: str | None = None


class Order(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    client_order_id: str = Field(default_factory=lambda: str(uuid4()))
    symbol: str
    side: OrderSide
    qty: float
    order_type: OrderType = OrderType.LIMIT
    limit_price: float | None = None
    stop_price: float | None = None
    status: OrderStatus = OrderStatus.CREATED
    asset_class: AssetClass = AssetClass.STOCK
    submitted_at: datetime | None = None
    filled_at: datetime | None = None
    filled_avg_price: float | None = None
    filled_qty: float = 0.0
    remaining_qty: float | None = None
    slippage: float = 0.0
    fees: float = 0.0
    submitted_quote_timestamp: datetime | None = None
    rejection_reason: str | None = None
    extended_hours: bool = False


class Quote(BaseModel):
    symbol: str
    bid: float
    ask: float
    last: float
    volume: int
    avg_volume: int
    timestamp: datetime = Field(default_factory=utc_now)
    source: str = "unknown"

    @property
    def spread(self) -> float:
        return max(self.ask - self.bid, 0.0)

    @property
    def spread_pct(self) -> float:
        return self.spread / self.last if self.last else 1.0

    @property
    def relative_volume(self) -> float:
        return self.volume / self.avg_volume if self.avg_volume else 0.0


class Bar(BaseModel):
    symbol: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int


class DataCapability(BaseModel):
    mode: MarketDataMode
    full_consolidated_equities: bool = False
    real_time_options: bool = False
    full_market_scanner: bool = False
    status_label: str = "Inactive"
    message: str = "Basic data mode active"
    checked_at: datetime = Field(default_factory=utc_now)


class HealthCheck(BaseModel):
    name: str
    ok: bool
    detail: str
    checked_at: datetime = Field(default_factory=utc_now)


class SystemStatus(BaseModel):
    engine_state: EngineState
    nancy_state: NancyState = NancyState.WATCHING
    trading_mode: TradingMode
    market_data: DataCapability
    turbo_enabled: bool
    high_conviction_enabled: bool
    live_trading_enabled: bool
    paper_trades_used: int = 0
    replay_trades_used: int = 0
    live_trades_used: int = 0
    checks: list[HealthCheck]


class InformationProvenance(BaseModel):
    source: str
    publication_timestamp: datetime | None = None
    retrieval_timestamp: datetime = Field(default_factory=utc_now)
    public_status: InformationStatus = InformationStatus.UNVERIFIED
    verification_status: str = "unverified"
    reliability: float = Field(default=0.0, ge=0.0, le=1.0)
    possible_mnpi: bool = False


class TrendScore(BaseModel):
    symbol: str
    score: int = Field(ge=0, le=100)
    timeframe_scores: dict[str, int]
    relative_strength: float
    regime_note: str


class ChartSignal(BaseModel):
    symbol: str
    confirmation: str
    patterns: list[str]
    support: float | None = None
    resistance: float | None = None
    vwap: float | None = None
    score: int = Field(ge=0, le=100)


class StrategySignal(BaseModel):
    strategy: str
    symbol: str
    direction: SignalDirection
    confidence: int = Field(ge=0, le=100)
    thesis: str
    stop_price: float | None = None
    target_price: float | None = None
    asset_class: AssetClass = AssetClass.STOCK
    metadata: dict[str, Any] = Field(default_factory=dict)


class DataFreshness(BaseModel):
    feed_type: FeedType = FeedType.QUOTES
    source_timestamp: datetime
    received_timestamp: datetime = Field(default_factory=utc_now)
    age_seconds: float = 0.0
    stale_threshold_seconds: float = 30.0
    stale: bool = False


class MarketSessionStatus(BaseModel):
    session: MarketSession = MarketSession.CLOSED
    label: str = "MARKET CLOSED"
    is_open: bool = False
    orders_allowed: bool = False
    extended_hours_supported: bool = False
    is_holiday: bool = False
    early_close: bool = False
    timezone: str = "America/New_York"
    as_of_america_new_york: datetime = Field(default_factory=utc_now)
    regular_open: datetime | None = None
    regular_close: datetime | None = None
    timestamp: datetime = Field(default_factory=utc_now)


class ScannerMetrics(BaseModel):
    symbols_scanned: int = 0
    raw_strategy_signals: int = 0
    qualified_symbols: int = 0
    approved: int = 0
    watching: int = 0
    rejected: int = 0
    stale: int = 0
    generated_at: datetime = Field(default_factory=utc_now)


class Opportunity(BaseModel):
    symbol: str
    direction: SignalDirection
    score: int = Field(ge=0, le=100)
    trend_score: int = Field(ge=0, le=100)
    chart_score: int = Field(ge=0, le=100)
    catalyst_score: int = Field(ge=0, le=100)
    execution_score: int = Field(ge=0, le=100)
    risk_meter: int = Field(ge=0, le=100)
    high_conviction_candidate: bool = False
    strategy: str
    thesis: str
    quote: Quote
    provenance: InformationProvenance
    trend_regime: str = "unclassified"
    trend_timeframe_scores: dict[str, int] = Field(default_factory=dict)
    chart_patterns: list[str] = Field(default_factory=list)
    support: float | None = None
    resistance: float | None = None
    vwap: float | None = None
    bar_data_timestamp: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)


class SignalEvidence(BaseModel):
    strategy: str
    family: SignalFamily
    direction: SignalDirection
    confidence: int = Field(ge=0, le=100)
    score: int = Field(ge=0, le=100)
    thesis: str
    raw_score: int = Field(default=0, ge=0, le=100)
    capped_contribution: float = 0.0
    family_cap: float = 0.0


class DecisionReason(BaseModel):
    code: DecisionReasonCode
    message: str
    severity: str = "info"


class ScoreComponent(BaseModel):
    name: str
    raw: float
    cap: float | None = None
    contribution: float
    note: str = ""


class OpportunityScoreBreakdown(BaseModel):
    base_score: float = 0.0
    family_contributions: dict[str, float] = Field(default_factory=dict)
    components: list[ScoreComponent] = Field(default_factory=list)
    independent_confirmation_bonus: float = 0.0
    duplicate_signal_penalty: float = 0.0
    conflict_penalty: float = 0.0
    freshness_penalty: float = 0.0
    risk_penalty: float = 0.0
    final_score: int = 0
    explanation: str = ""


class CompositeOpportunity(Opportunity):
    ticker: str
    composite_opportunity_score: int = Field(ge=0, le=100)
    opportunity_score: int = Field(default=0, ge=0, le=100)
    trend_score_1m: int = Field(default=0, ge=0, le=100)
    trend_score_5m: int = Field(default=0, ge=0, le=100)
    trend_score_15m: int = Field(default=0, ge=0, le=100)
    trend_score_1h: int = Field(default=0, ge=0, le=100)
    trend_score_daily: int = Field(default=0, ge=0, le=100)
    trend_score_weekly: int = Field(default=0, ge=0, le=100)
    relative_strength_score: int = Field(default=0, ge=0, le=100)
    catalyst_persistence_score: int = Field(default=0, ge=0, le=100)
    options_score: int = Field(default=0, ge=0, le=100)
    execution_quality_score: int = Field(default=0, ge=0, le=100)
    opportunity_score_breakdown: OpportunityScoreBreakdown = Field(
        default_factory=OpportunityScoreBreakdown
    )
    risk_score: int = Field(default=0, ge=0, le=100)
    volume_liquidity_score: int = Field(ge=0, le=100)
    volatility_score: int = Field(ge=0, le=100)
    detected_strategies: list[str] = Field(default_factory=list)
    raw_strategy_signals: list[SignalEvidence] = Field(default_factory=list)
    confirming_signals: list[SignalEvidence] = Field(default_factory=list)
    conflicting_signals: list[SignalEvidence] = Field(default_factory=list)
    independent_confirmation_count: int = 0
    confidence: int = Field(default=0, ge=0, le=100)
    classification: str = "normal"
    proposed_entry: float = 0.0
    stop: float | None = None
    targets: list[float] = Field(default_factory=list)
    reward_risk: float = 0.0
    spread: float = 0.0
    expected_slippage: float = 0.0
    risk_amount: float = 0.0
    proposed_position_size: float = 0.0
    approval_status: str = "watching"
    rejection_reasons: list[str] = Field(default_factory=list)
    approval_reasons: list[str] = Field(default_factory=list)
    rejection_reason_codes: list[DecisionReasonCode] = Field(default_factory=list)
    approval_reason_codes: list[DecisionReasonCode] = Field(default_factory=list)
    decision_reasons: list[DecisionReason] = Field(default_factory=list)
    last_data_timestamp: datetime = Field(default_factory=utc_now)
    data_freshness: DataFreshness
    freshness_by_feed: dict[str, DataFreshness] = Field(default_factory=dict)
    lifecycle: list[OpportunityLifecycleState] = Field(
        default_factory=lambda: [
            OpportunityLifecycleState.SCANNED,
            OpportunityLifecycleState.QUALIFIED,
            OpportunityLifecycleState.WATCHING,
        ]
    )
    raw_strategy_signal_count: int = 0
    high_conviction_eligible: bool = False


class ScannerSnapshot(BaseModel):
    opportunities: list[CompositeOpportunity] = Field(default_factory=list)
    metrics: ScannerMetrics = Field(default_factory=ScannerMetrics)
    market_session: MarketSessionStatus = Field(default_factory=MarketSessionStatus)
    nancy_state: NancyState = NancyState.WATCHING


class RiskSnapshot(BaseModel):
    score: int = Field(ge=0, le=100)
    level: RiskLevel
    daily_loss_remaining: float
    weekly_drawdown_remaining: float
    monthly_drawdown_remaining: float
    concentration: float
    correlation_note: str
    blockers: list[str] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=utc_now)


class TradeApproval(BaseModel):
    approved: bool
    max_position_value: float = 0.0
    planned_risk: float = 0.0
    risk_snapshot: RiskSnapshot
    reasons: list[str] = Field(default_factory=list)
    approval_reasons: list[str] = Field(default_factory=list)
    drawdown_mode: DrawdownMode = DrawdownMode.NORMAL


class ExecutionPlan(BaseModel):
    decision: ExecutionDecision
    order_type: OrderType | None
    limit_price: float | None
    reason: str
    expected_slippage_pct: float


class StrategyMetric(BaseModel):
    name: str
    enabled: bool = True
    weight: float = 1.0
    win_rate: float = 0.0
    expectancy: float = 0.0
    profit_factor: float = 0.0
    drawdown: float = 0.0
    sharpe: float = 0.0
    sortino: float = 0.0
    sample_size: int = 0
    regime: str = "unclassified"


class DailyPlan(BaseModel):
    market_regime: str
    best_sectors: list[str]
    top_candidates: list[Opportunity]
    bullish_scenario: str
    bearish_scenario: str
    no_trade: str
    generated_at: datetime = Field(default_factory=utc_now)


class BacktestResult(BaseModel):
    strategy: str
    trades: int
    pnl: float
    win_rate: float
    expectancy: float
    profit_factor: float
    max_drawdown: float
    sharpe: float
    sortino: float
    includes_losers: bool


class LiveTradingGateStatus(BaseModel):
    eligible: bool
    checks: list[HealthCheck]
    typed_confirmation_required: str = "ENABLE LIVE TRADING"
    message: str


class ManagedPosition(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    journal_id: str
    symbol: str
    qty: float
    entry_price: float
    current_price: float
    stop_price: float
    initial_stop_price: float
    target_price: float
    trailing_stop_price: float
    high_water_mark: float
    low_water_mark: float
    setup_type: str
    high_conviction: bool = False
    opened_at: datetime = Field(default_factory=utc_now)
    last_action: str = "monitor"
    partial_profit_taken: bool = False
    pyramid_count: int = 0
    max_favorable_excursion: float = 0.0
    max_adverse_excursion: float = 0.0


class PositionManagementDecision(BaseModel):
    symbol: str
    action: str
    reason: str
    qty: float = 0.0
    order: Order | None = None
    price: float | None = None
    timestamp: datetime = Field(default_factory=utc_now)


class TradeJournalEntry(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    session_id: str | None = None
    timestamp: datetime = Field(default_factory=utc_now)
    ticker: str
    side: str
    setup_type: str
    decision: JournalDecision = JournalDecision.CONSIDERED
    trend_result: dict[str, Any] = Field(default_factory=dict)
    chart_result: dict[str, Any] = Field(default_factory=dict)
    opportunity_score: int = 0
    confidence: int = 0
    high_conviction: bool = False
    entry_proposal: dict[str, Any] = Field(default_factory=dict)
    actual_fill: dict[str, Any] = Field(default_factory=dict)
    quantity: float = 0.0
    position_value: float = 0.0
    portfolio_exposure: float = 0.0
    stop: float | None = None
    targets: list[float] = Field(default_factory=list)
    risk_amount: float = 0.0
    estimated_reward_risk: float = 0.0
    spread: float = 0.0
    slippage: float = 0.0
    approval_reasons: list[str] = Field(default_factory=list)
    rejection_reasons: list[str] = Field(default_factory=list)
    approval_reason_codes: list[DecisionReasonCode] = Field(default_factory=list)
    rejection_reason_codes: list[DecisionReasonCode] = Field(default_factory=list)
    lifecycle: list[str] = Field(default_factory=list)
    scanner_context: dict[str, Any] = Field(default_factory=dict)
    management_actions: list[dict[str, Any]] = Field(default_factory=list)
    exit: dict[str, Any] = Field(default_factory=dict)
    realized_pnl: float = 0.0
    pnl_pct: float = 0.0
    max_favorable_excursion: float = 0.0
    max_adverse_excursion: float = 0.0
    holding_time_seconds: float = 0.0


class EquityCurvePoint(BaseModel):
    timestamp: datetime = Field(default_factory=utc_now)
    equity: float
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0


class RejectedOpportunityStats(BaseModel):
    total: int = 0
    by_reason: dict[str, int] = Field(default_factory=dict)


class PerformanceMetrics(BaseModel):
    sample_size: int
    insufficient_sample: bool
    win_rate: float | None = None
    loss_rate: float | None = None
    average_winner: float | None = None
    average_loser: float | None = None
    win_loss_ratio: float | None = None
    profit_factor: float | None = None
    expectancy: float | None = None
    max_drawdown: float | None = None
    current_drawdown: float | None = None
    sharpe_ratio: float | None = None
    sortino_ratio: float | None = None
    average_trade_duration_seconds: float | None = None
    trades_by_setup: dict[str, int] = Field(default_factory=dict)
    performance_by_setup: dict[str, float] = Field(default_factory=dict)
    performance_by_opportunity_score_range: dict[str, float] = Field(default_factory=dict)
    performance_by_confidence: dict[str, float] = Field(default_factory=dict)
    normal_vs_high_conviction: dict[str, dict[str, float | int]] = Field(default_factory=dict)
    rejected_opportunities: RejectedOpportunityStats = Field(default_factory=RejectedOpportunityStats)


class PaperSessionStatus(BaseModel):
    session_id: str | None = None
    state: PaperSessionState = PaperSessionState.STOPPED
    started_at: datetime | None = None
    stopped_at: datetime | None = None
    last_tick_at: datetime | None = None
    loop_interval_seconds: float = 5.0
    starting_equity: float = 2000.0
    trades_today: int = 0
    paper_trades_used: int = 0
    replay_trades_used: int = 0
    live_trades_used: int = 0
    trades_remaining: int = 4
    nancy_state: NancyState = NancyState.WATCHING
    drawdown_mode: DrawdownMode = DrawdownMode.NORMAL
    market_status: str = "paper-open"
    market_session: MarketSessionStatus = Field(default_factory=MarketSessionStatus)
    open_positions: int = 0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    daily_pnl: float = 0.0
    risk_events: list[str] = Field(default_factory=list)
    last_action: str = "idle"
    trading_date: str | None = None
    broker_state: dict[str, Any] = Field(default_factory=dict)
    entry_blockers: list[str] = Field(default_factory=list)
    halt_latched: bool = False
    broker_kind: str = "local"


class ReplayPracticeConfig(BaseModel):
    replay_date: date
    starting_balance: float = Field(default=2000.0, gt=0)
    speed: ReplaySpeed = ReplaySpeed.ONE_X


class ReplayPracticeStatus(BaseModel):
    session_id: str | None = None
    mode: TradingMode = TradingMode.REPLAY_PRACTICE
    state: ReplaySessionState = ReplaySessionState.STOPPED
    replay_date: date | None = None
    speed: ReplaySpeed = ReplaySpeed.ONE_X
    started_at: datetime | None = None
    stopped_at: datetime | None = None
    last_tick_at: datetime | None = None
    simulated_clock: datetime | None = None
    starting_equity: float = 2000.0
    current_equity: float = 2000.0
    daily_pnl: float = 0.0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    trades_today: int = 0
    paper_trades_used: int = 0
    replay_trades_used: int = 0
    live_trades_used: int = 0
    trades_remaining: int = 4
    nancy_state: NancyState = NancyState.WATCHING
    drawdown_mode: DrawdownMode = DrawdownMode.NORMAL
    market_status: str = "REPLAY STOPPED"
    market_session: MarketSessionStatus = Field(default_factory=MarketSessionStatus)
    open_positions: int = 0
    completed_trades: int = 0
    rejected_opportunities: int = 0
    risk_events: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    last_action: str = "idle"
    options_data_available: bool = False
    historical_data_source: str = "basic_demo_historical"
    broker_state: dict[str, Any] = Field(default_factory=dict)
    opportunity_accounting: OpportunityAccounting = Field(default_factory=lambda: OpportunityAccounting())


class CompletedTradeLedgerEntry(BaseModel):
    journal_id: str
    session_id: str | None = None
    ticker: str
    side: str
    setup_type: str
    opened_at: datetime
    closed_at: datetime
    quantity: float = 0.0
    gross_pnl: float = 0.0
    fees: float = 0.0
    net_pnl: float = 0.0
    slippage: float = 0.0
    high_conviction: bool = False
    holding_time_seconds: float = 0.0
    source: str = "journal"


class PerformanceReconciliation(BaseModel):
    starting_equity: float
    ending_equity: float
    realized_pnl: float
    unrealized_pnl: float = 0.0
    fees: float = 0.0
    slippage: float = 0.0
    ledger_net_pnl: float
    reported_net_pnl: float
    reconciliation_error: float
    reconciled: bool


class OpportunityAccounting(BaseModel):
    raw_strategy_detections: int = 0
    duplicate_correlated_signals_suppressed: int = 0
    composite_opportunities_created: int = 0
    composite_opportunities_evaluated: int = 0
    composite_opportunities_rejected: int = 0
    approved_opportunities: int = 0
    executed_trades: int = 0


class ReplayDayReport(BaseModel):
    session_id: str
    replay_date: date
    generated_at: datetime = Field(default_factory=utc_now)
    starting_balance: float
    ending_balance: float
    profit_loss: float
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    fees: float = 0.0
    slippage: float = 0.0
    return_pct: float
    number_of_trades: int
    winners: int
    losers: int
    win_rate: float | None = None
    average_winner: float | None = None
    average_loser: float | None = None
    expectancy: float | None = None
    max_drawdown: float
    profit_factor: float | None = None
    strategies_used: dict[str, int] = Field(default_factory=dict)
    rejected_opportunities: int = 0
    high_conviction_trades: int = 0
    biggest_winner: dict[str, Any] | None = None
    biggest_loser: dict[str, Any] | None = None
    estimated_slippage: float = 0.0
    completed_trade_ledger: list[CompletedTradeLedgerEntry] = Field(default_factory=list)
    reconciliation: PerformanceReconciliation | None = None
    opportunity_accounting: OpportunityAccounting = Field(default_factory=OpportunityAccounting)
    limitations: list[str] = Field(default_factory=list)


class ValidationThresholds(BaseModel):
    min_completed_trades: int = 100
    max_drawdown_pct: float = 0.25
    min_profit_factor: float = 1.05
    min_expectancy: float = 0.0
    max_top_trade_dependency_pct: float = 0.5
    min_profitable_regimes: int = 2
    paper_expectancy_tolerance_pct: float = 0.5


class FrozenValidationConfig(BaseModel):
    validation_config_id: str
    created_at: datetime = Field(default_factory=utc_now)
    frozen: bool = True
    deterministic_seed: int = 42
    code_version: str = "local-workspace"
    data_provider: str = "basic_demo_historical"
    starting_balance: float = 2000.0
    trading_mode: TradingMode = TradingMode.REPLAY_PRACTICE
    strategy_versions: dict[str, str] = Field(default_factory=dict)
    scoring_weights: dict[str, Any] = Field(default_factory=dict)
    opportunity_thresholds: dict[str, Any] = Field(default_factory=dict)
    risk_rules: dict[str, Any] = Field(default_factory=dict)
    position_sizing_rules: dict[str, Any] = Field(default_factory=dict)
    high_conviction_rules: dict[str, Any] = Field(default_factory=dict)
    trade_frequency_rules: dict[str, Any] = Field(default_factory=dict)
    stop_target_logic: dict[str, Any] = Field(default_factory=dict)
    options_rules: dict[str, Any] = Field(default_factory=dict)
    market_regime_settings: dict[str, Any] = Field(default_factory=dict)
    ai_configuration: dict[str, Any] = Field(default_factory=dict)
    raw_settings: dict[str, Any] = Field(default_factory=dict)


class ValidationRunRequest(BaseModel):
    start_date: date
    end_date: date
    starting_balance: float = Field(default=2000.0, gt=0)
    official: bool = True
    partition: ValidationPartition = ValidationPartition.OUT_OF_SAMPLE
    mode: ValidationRunMode = ValidationRunMode.BLIND_HISTORICAL
    data_mode: MarketDataMode = MarketDataMode.BASIC
    deterministic_seed: int = 42
    tick_minutes: int = Field(default=15, ge=1, le=60)
    max_sessions: int | None = Field(default=None, ge=1)
    label: str = "Blind Historical Validation"


class WalkForwardValidationRequest(BaseModel):
    start_date: date
    end_date: date
    training_months: int = Field(default=3, ge=1, le=12)
    validation_months: int = Field(default=1, ge=1, le=6)
    starting_balance: float = Field(default=2000.0, gt=0)
    deterministic_seed: int = 42
    tick_minutes: int = Field(default=30, ge=1, le=60)
    max_windows: int | None = Field(default=None, ge=1)


class BasicVsFullMarketValidationRequest(BaseModel):
    start_date: date
    end_date: date
    starting_balance: float = Field(default=2000.0, gt=0)
    deterministic_seed: int = 42
    tick_minutes: int = Field(default=30, ge=1, le=60)
    estimated_subscription_cost: float = 0.0
    max_sessions: int | None = Field(default=None, ge=1)


class DataQualityReport(BaseModel):
    real_historical_data: bool = False
    missing_bars: int = 0
    missing_quotes: int = 0
    missing_option_chains: int = 0
    stale_records: int = 0
    unavailable_news: int = 0
    unavailable_sec_filings: int = 0
    unavailable_macro: int = 0
    data_gaps: int = 0
    corrupt_records: int = 0
    substitutions_modeling: list[str] = Field(default_factory=list)
    future_leakage_events: int = 0
    metrics_reconciled: bool = True
    reconciliation_error: float = 0.0
    invalid: bool = False
    notes: list[str] = Field(default_factory=list)


class OutlierDependencyReport(BaseModel):
    total_profit: float = 0.0
    largest_trade_profit: float = 0.0
    largest_trade_dependency_pct: float = 0.0
    without_top_1_winner: float = 0.0
    without_top_3_winners: float = 0.0
    without_high_conviction_trades: float = 0.0
    highly_dependent: bool = False
    notes: list[str] = Field(default_factory=list)


class ValidationPerformanceMetrics(BaseModel):
    starting_balance: float
    ending_balance: float
    net_pnl: float
    return_pct: float
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    breakeven_trades: int = 0
    win_rate: float | None = None
    average_winner: float | None = None
    average_loser: float | None = None
    largest_winner: float | None = None
    largest_loser: float | None = None
    expectancy_per_trade: float | None = None
    profit_factor: float | None = None
    sharpe_ratio: float | None = None
    sortino_ratio: float | None = None
    maximum_drawdown: float = 0.0
    maximum_drawdown_pct: float = 0.0
    average_drawdown: float = 0.0
    recovery_time_periods: int | None = None
    consecutive_wins: int = 0
    consecutive_losses: int = 0
    average_holding_period_seconds: float | None = None
    average_exposure: float = 0.0
    estimated_slippage: float = 0.0
    fees: float = 0.0
    rejected_opportunities: int = 0
    canceled_orders: int = 0
    skipped_opportunities: int = 0
    failed_high_conviction_candidates: int = 0
    high_conviction_performance: dict[str, float | int] = Field(default_factory=dict)
    normal_turbo_performance: dict[str, float | int] = Field(default_factory=dict)
    stock_performance: dict[str, float | int] = Field(default_factory=dict)
    options_performance: dict[str, float | int] = Field(default_factory=dict)
    long_performance: dict[str, float | int] = Field(default_factory=dict)
    short_bearish_performance: dict[str, float | int] = Field(default_factory=dict)
    performance_by_strategy: dict[str, float] = Field(default_factory=dict)
    performance_by_market_regime: dict[str, float] = Field(default_factory=dict)
    performance_by_time_of_day: dict[str, float] = Field(default_factory=dict)
    performance_by_opportunity_score_bucket: dict[str, float] = Field(default_factory=dict)
    completed_trade_ledger: list[CompletedTradeLedgerEntry] = Field(default_factory=list)
    reconciliation: PerformanceReconciliation | None = None
    opportunity_accounting: OpportunityAccounting = Field(default_factory=OpportunityAccounting)


class ValidationDailyResult(BaseModel):
    replay_date: date
    starting_balance: float
    ending_balance: float
    pnl: float
    trades: int
    rejected_opportunities: int
    market_regime: str
    data_quality: DataQualityReport = Field(default_factory=DataQualityReport)


class ValidationRunResult(BaseModel):
    run_id: str
    run_number: int
    mode: ValidationRunMode
    partition: ValidationPartition
    label: str
    status: ValidationStatus
    validation_config_id: str
    official: bool
    anti_cherry_picking_passed: bool
    start_date: date
    end_date: date
    generated_at: datetime = Field(default_factory=utc_now)
    simulated_start: datetime | None = None
    simulated_end: datetime | None = None
    market_regime: str = "mixed"
    current_balance: float = 2000.0
    metrics: ValidationPerformanceMetrics
    data_quality: DataQualityReport = Field(default_factory=DataQualityReport)
    outlier_dependency: OutlierDependencyReport = Field(default_factory=OutlierDependencyReport)
    strategy_contribution: dict[str, float] = Field(default_factory=dict)
    regime_breakdown: dict[str, float] = Field(default_factory=dict)
    daily_results: list[ValidationDailyResult] = Field(default_factory=list)
    failure_reasons: list[str] = Field(default_factory=list)
    thresholds: ValidationThresholds = Field(default_factory=ValidationThresholds)


class WalkForwardWindowResult(BaseModel):
    window_id: str
    train_start: date
    train_end: date
    validation_start: date
    validation_end: date
    train_result: ValidationRunResult
    validation_result: ValidationRunResult


class WalkForwardValidationResult(BaseModel):
    run_id: str
    validation_config_id: str
    status: ValidationStatus
    windows: list[WalkForwardWindowResult] = Field(default_factory=list)
    aggregate_validation_metrics: ValidationPerformanceMetrics
    failure_reasons: list[str] = Field(default_factory=list)


class BasicVsFullMarketComparisonResult(BaseModel):
    run_id: str
    validation_config_id: str
    basic_result: ValidationRunResult
    full_market_result: ValidationRunResult
    estimated_subscription_cost: float = 0.0
    opportunities_detected_delta: int = 0
    trades_executed_delta: int = 0
    average_execution_quality_delta: float = 0.0
    options_visibility_delta: int = 0
    pnl_delta: float = 0.0
    drawdown_delta: float = 0.0
    expectancy_delta: float = 0.0
    full_market_net_advantage: float = 0.0
    conclusion: str = "INSUFFICIENT DATA"


class LiveValidationReadinessReport(BaseModel):
    status: ValidationStatus
    historical_validation_passed: bool = False
    paper_validation_passed: bool = False
    sufficient_sample: bool = False
    live_gate_still_required: bool = True
    message: str = "Live trading remains disabled. Validation cannot activate live trading."
    checks: list[HealthCheck] = Field(default_factory=list)


class EODReport(BaseModel):
    session_id: str
    generated_at: datetime = Field(default_factory=utc_now)
    starting_equity: float
    ending_equity: float
    realized_pnl: float
    unrealized_pnl: float
    number_of_trades: int
    winners: int
    losers: int
    rejected_setups: int
    best_trade: dict[str, Any] | None = None
    worst_trade: dict[str, Any] | None = None
    normal_vs_high_conviction: dict[str, dict[str, float | int]] = Field(default_factory=dict)
    max_intraday_drawdown: float
    risk_limit_events: list[str] = Field(default_factory=list)
    emergency_halt_events: list[str] = Field(default_factory=list)
    best_setups: dict[str, float] = Field(default_factory=dict)
    learning: list[str] = Field(default_factory=list)
    performance_reconciliation: PerformanceReconciliation | None = None
