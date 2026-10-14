from enum import StrEnum


class TradingMode(StrEnum):
    PAPER = "paper"
    LIVE = "live"
    REPLAY_PRACTICE = "replay_practice"
    MONTHLY_HISTORICAL_REPLAY = "monthly_historical_replay"
    RESEARCH_BACKTEST = "retrospective_research_backtest"


class MarketDataMode(StrEnum):
    BASIC = "basic"
    FULL_MARKET = "full_market"


class EngineState(StrEnum):
    STARTING = "starting"
    READY = "ready"
    PAUSED = "paused"
    HALTED = "halted"
    DEGRADED = "degraded"


class RiskLevel(StrEnum):
    LOW = "LOW"
    MODERATE = "MODERATE"
    ELEVATED = "ELEVATED"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"
    MARKETABLE_LIMIT = "marketable_limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"


class AssetClass(StrEnum):
    STOCK = "stock"
    OPTION = "option"
    OPTION_SPREAD = "option_spread"


class SignalDirection(StrEnum):
    LONG = "long"
    SHORT = "short"
    LONG_CALL = "long_call"
    LONG_PUT = "long_put"
    DEBIT_CALL_SPREAD = "debit_call_spread"
    DEBIT_PUT_SPREAD = "debit_put_spread"
    FLAT = "flat"


class OrderStatus(StrEnum):
    CREATED = "created"
    SUBMITTED = "submitted"
    ACCEPTED = "accepted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"
    EXPIRED = "expired"


class TradeState(StrEnum):
    SIGNAL = "signal"
    RISK_CHECK = "risk_check"
    APPROVED = "approved"
    ORDER_SENT = "order_sent"
    POSITION_OPEN = "position_open"
    POSITION_MANAGED = "position_managed"
    EXIT_PENDING = "exit_pending"
    CLOSED = "closed"


class InformationStatus(StrEnum):
    PUBLIC = "public"
    UNVERIFIED = "unverified"
    POSSIBLE_MNPI = "possible_mnpi"
    BLOCKED = "blocked"


class ExecutionDecision(StrEnum):
    LIMIT = "limit"
    MARKETABLE_LIMIT = "marketable_limit"
    WAIT = "wait"
    PARTIAL_ENTRY = "partial_entry"
    REJECT = "reject"


class PaperSessionState(StrEnum):
    STOPPED = "stopped"
    RUNNING = "running"
    PAUSED = "paused"
    HALTED = "halted"


class ReplaySessionState(StrEnum):
    STOPPED = "stopped"
    RUNNING = "running"
    PAUSED = "paused"
    HALTED = "halted"
    COMPLETED = "completed"


class ReplaySpeed(StrEnum):
    ONE_X = "1x"
    FIVE_X = "5x"
    TWENTY_X = "20x"
    INSTANT = "instant"


class ValidationRunMode(StrEnum):
    BLIND_HISTORICAL = "blind_historical"
    WALK_FORWARD = "walk_forward"
    FINAL_HOLDOUT = "final_holdout"
    BASIC_VS_FULL_AB = "basic_vs_full_ab"
    REAL_TIME_PAPER = "real_time_paper"


class ValidationPartition(StrEnum):
    TRAIN = "TRAIN"
    VALIDATION = "VALIDATION"
    OUT_OF_SAMPLE = "OUT_OF_SAMPLE"
    FINAL_HOLDOUT = "FINAL_HOLDOUT"


class ValidationStatus(StrEnum):
    INSUFFICIENT_DATA = "INSUFFICIENT DATA"
    TESTING = "TESTING"
    FAILED = "FAILED"
    PROMISING = "PROMISING"
    PAPER_VALIDATION_REQUIRED = "PAPER VALIDATION REQUIRED"
    LIVE_VALIDATION_READY = "LIVE VALIDATION READY"
    INVALID_DATA_QUALITY = "INVALID DATA QUALITY"
    OFFICIAL_VALIDATION_INVALID = "OFFICIAL_VALIDATION_INVALID"
    RESEARCH_REPLAY_NOT_OFFICIAL = "RESEARCH REPLAY - NOT OFFICIAL VALIDATION"


class JournalDecision(StrEnum):
    CONSIDERED = "considered"
    APPROVED = "approved"
    REJECTED = "rejected"
    ENTERED = "entered"
    MANAGED = "managed"
    EXITED = "exited"


class DrawdownMode(StrEnum):
    NORMAL = "normal"
    CAUTION = "caution"
    DEFENSIVE = "defensive"
    EMERGENCY_HALT = "emergency_halt"


class NancyState(StrEnum):
    MARKET_CLOSED = "MARKET CLOSED"
    WATCHING = "WATCHING"
    SCANNING = "SCANNING"
    EVALUATING = "EVALUATING"
    APPROVED = "APPROVED"
    ENTERING = "ENTERING"
    MANAGING = "MANAGING"
    PAUSED = "PAUSED"
    REDUCED_RISK = "REDUCED RISK"
    HALTED = "HALTED"
    DATA_STALE = "DATA STALE"
    RECONCILIATION_REQUIRED = "RECONCILIATION REQUIRED"


class MarketSession(StrEnum):
    PREMARKET = "premarket"
    REGULAR = "regular"
    AFTER_HOURS = "after_hours"
    CLOSED = "closed"
    HOLIDAY = "holiday"


class OpportunityLifecycleState(StrEnum):
    SCANNED = "SCANNED"
    QUALIFIED = "QUALIFIED"
    WATCHING = "WATCHING"
    APPROVED = "APPROVED"
    ORDER_SENT = "ORDER SENT"
    PARTIALLY_FILLED = "PARTIALLY FILLED"
    FILLED = "FILLED"
    MANAGING = "MANAGING"
    CLOSED = "CLOSED"
    REJECTED = "REJECTED"


class SignalFamily(StrEnum):
    MOMENTUM = "momentum"
    BREAKOUT = "breakout"
    TREND = "trend"
    MEAN_REVERSION = "mean_reversion"
    CATALYST = "catalyst"
    OPTIONS = "options"
    CHART_PATTERN = "chart_pattern"
    RELATIVE_STRENGTH = "relative_strength"
    VWAP = "vwap"


class FeedType(StrEnum):
    QUOTES = "quotes"
    TRADES = "trades"
    BARS = "bars"
    NEWS = "news"
    SEC_FILINGS = "sec_filings"
    MACRO = "macro"


class DecisionReasonCode(StrEnum):
    APPROVED = "APPROVED"
    RISK_TOO_HIGH = "RISK_TOO_HIGH"
    DATA_STALE = "DATA_STALE"
    MARKET_CLOSED = "MARKET_CLOSED"
    SPREAD_TOO_WIDE = "SPREAD_TOO_WIDE"
    CONFLICTING_SIGNALS = "CONFLICTING_SIGNALS"
    LOW_RR = "LOW_RR"
    INSUFFICIENT_LIQUIDITY = "INSUFFICIENT_LIQUIDITY"
    MAX_DAILY_TRADES = "MAX_DAILY_TRADES"
    CORRELATED_EXPOSURE = "CORRELATED_EXPOSURE"
    OPPORTUNITY_TOO_LOW = "OPPORTUNITY_TOO_LOW"
    BUYING_POWER = "BUYING_POWER"
    DRAWDOWN_LIMIT = "DRAWDOWN_LIMIT"
    MNPI_BLOCKED = "MNPI_BLOCKED"
    INVALID_STOP = "INVALID_STOP"
    PORTFOLIO_EXPOSURE = "PORTFOLIO_EXPOSURE"
    POSITION_CONCENTRATION = "POSITION_CONCENTRATION"
    HIGH_CONVICTION_FAILED = "HIGH_CONVICTION_FAILED"
    EXECUTION_REJECTED = "EXECUTION_REJECTED"
    HISTORICAL_DATA_MISSING = "HISTORICAL_DATA_MISSING"
    HISTORICAL_OPTIONS_UNAVAILABLE = "HISTORICAL_OPTIONS_UNAVAILABLE"
