"use client";

import {
  Activity,
  AlertTriangle,
  BarChart3,
  Bell,
  Brain,
  CalendarClock,
  CheckCircle2,
  ChevronRight,
  DatabaseZap,
  Gauge,
  LineChart,
  Pause,
  Play,
  Radar,
  RefreshCw,
  ShieldAlert,
  Siren,
  SlidersHorizontal,
  SquareStack,
  Target,
  TrendingUp,
  WalletCards,
  XCircle
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import { classForValidationStatus, parsePositiveIntegerOrNull } from "./validationLab";
import { api, ApiError, ConnectionChangedError, setOperatorToken } from "./apiClient";

type DataCapability = {
  mode: "basic" | "full_market";
  full_consolidated_equities: boolean;
  real_time_options: boolean;
  full_market_scanner: boolean;
  status_label: string;
  message: string;
  checked_at: string;
};

type HealthCheck = { name: string; ok: boolean; detail: string };
type SystemStatus = {
  engine_state: string;
  nancy_state: string;
  trading_mode: "paper" | "live" | "replay_practice";
  market_data: DataCapability;
  turbo_enabled: boolean;
  high_conviction_enabled: boolean;
  live_trading_enabled: boolean;
  paper_trades_used: number;
  replay_trades_used: number;
  live_trades_used: number;
  checks: HealthCheck[];
};

type Account = {
  equity: number;
  buying_power: number;
  cash: number;
  day_pnl: number;
  week_pnl: number;
  month_pnl: number;
  realized_pnl: number;
  unrealized_pnl: number;
  open_pl: number;
  current_drawdown: number;
  max_drawdown: number;
};

type Risk = {
  score: number;
  level: string;
  daily_loss_remaining: number;
  weekly_drawdown_remaining: number;
  monthly_drawdown_remaining: number;
  concentration: number;
  correlation_note: string;
  blockers: string[];
};

type Quote = {
  symbol: string;
  bid: number;
  ask: number;
  last: number;
  volume: number;
  avg_volume: number;
  timestamp: string;
};

type SignalEvidence = {
  strategy: string;
  family: string;
  direction: string;
  confidence: number;
  score: number;
  thesis: string;
  raw_score: number;
  capped_contribution: number;
  family_cap: number;
};

type DataFreshness = {
  feed_type: string;
  source_timestamp: string;
  received_timestamp: string;
  age_seconds: number;
  stale_threshold_seconds: number;
  stale: boolean;
};

type DecisionReason = {
  code: string;
  message: string;
  severity: string;
};

type ScoreComponent = {
  name: string;
  raw: number;
  cap?: number | null;
  contribution: number;
  note: string;
};

type ScoreBreakdown = {
  base_score: number;
  family_contributions: Record<string, number>;
  components: ScoreComponent[];
  independent_confirmation_bonus: number;
  duplicate_signal_penalty: number;
  conflict_penalty: number;
  freshness_penalty: number;
  risk_penalty: number;
  final_score: number;
  explanation: string;
};

type Opportunity = {
  symbol: string;
  ticker: string;
  direction: string;
  score: number;
  composite_opportunity_score: number;
  opportunity_score: number;
  trend_score_1m: number;
  trend_score_5m: number;
  trend_score_15m: number;
  trend_score_1h: number;
  trend_score_daily: number;
  trend_score_weekly: number;
  trend_score: number;
  chart_score: number;
  catalyst_score: number;
  execution_score: number;
  execution_quality_score: number;
  relative_strength_score: number;
  catalyst_persistence_score: number;
  options_score: number;
  risk_score: number;
  volume_liquidity_score: number;
  volatility_score: number;
  risk_meter: number;
  high_conviction_candidate: boolean;
  classification: string;
  strategy: string;
  thesis: string;
  quote: Quote;
  trend_regime: string;
  chart_patterns: string[];
  support?: number | null;
  resistance?: number | null;
  vwap?: number | null;
  detected_strategies: string[];
  raw_strategy_signals: SignalEvidence[];
  confirming_signals: SignalEvidence[];
  conflicting_signals: SignalEvidence[];
  independent_confirmation_count: number;
  confidence: number;
  proposed_entry: number;
  stop?: number | null;
  targets: number[];
  reward_risk: number;
  spread: number;
  expected_slippage: number;
  risk_amount: number;
  proposed_position_size: number;
  approval_status: string;
  rejection_reasons: string[];
  approval_reasons: string[];
  rejection_reason_codes: string[];
  approval_reason_codes: string[];
  decision_reasons: DecisionReason[];
  last_data_timestamp: string;
  data_freshness: DataFreshness;
  freshness_by_feed: Record<string, DataFreshness>;
  opportunity_score_breakdown: ScoreBreakdown;
  lifecycle: string[];
  raw_strategy_signal_count: number;
  high_conviction_eligible: boolean;
};

type Position = {
  symbol: string;
  asset_class: string;
  qty: number;
  avg_entry_price: number;
  market_price: number;
  unrealized_pnl: number;
  stop_price?: number | null;
  target_price?: number | null;
  trailing_stop_price?: number | null;
  current_management_action?: string;
  high_conviction?: boolean;
  setup_type?: string | null;
};

type Order = {
  id: string;
  symbol: string;
  side: string;
  qty: number;
  status: string;
  limit_price: number | null;
};

type Strategy = {
  name: string;
  enabled: boolean;
  weight: number;
  win_rate: number;
  expectancy: number;
  profit_factor: number;
  drawdown: number;
  sample_size: number;
};

type PaperSession = {
  session_id: string | null;
  state: string;
  started_at: string | null;
  stopped_at: string | null;
  last_tick_at: string | null;
  loop_interval_seconds: number;
  starting_equity: number;
  trades_today: number;
  paper_trades_used: number;
  replay_trades_used: number;
  live_trades_used: number;
  trades_remaining: number;
  nancy_state: string;
  drawdown_mode: string;
  market_status: string;
  market_session: MarketSessionStatus;
  open_positions: number;
  realized_pnl: number;
  unrealized_pnl: number;
  daily_pnl: number;
  risk_events: string[];
  last_action: string;
};

type ReplaySpeed = "1x" | "5x" | "20x" | "instant";

type CompletedTradeLedgerEntry = {
  journal_id: string;
  session_id: string | null;
  ticker: string;
  side: string;
  setup_type: string;
  opened_at: string;
  closed_at: string;
  quantity: number;
  gross_pnl: number;
  fees: number;
  net_pnl: number;
  slippage: number;
  high_conviction: boolean;
  holding_time_seconds: number;
  source: string;
};

type PerformanceReconciliation = {
  starting_equity: number;
  ending_equity: number;
  realized_pnl: number;
  unrealized_pnl: number;
  fees: number;
  slippage: number;
  ledger_net_pnl: number;
  reported_net_pnl: number;
  reconciliation_error: number;
  reconciled: boolean;
};

type OpportunityAccounting = {
  raw_strategy_detections: number;
  duplicate_correlated_signals_suppressed: number;
  composite_opportunities_created: number;
  composite_opportunities_evaluated: number;
  composite_opportunities_rejected: number;
  approved_opportunities: number;
  executed_trades: number;
};

type ReplayStatus = {
  session_id: string | null;
  mode: "replay_practice";
  state: string;
  replay_date: string | null;
  speed: ReplaySpeed;
  started_at: string | null;
  stopped_at: string | null;
  last_tick_at: string | null;
  simulated_clock: string | null;
  starting_equity: number;
  current_equity: number;
  daily_pnl: number;
  realized_pnl: number;
  unrealized_pnl: number;
  trades_today: number;
  paper_trades_used: number;
  replay_trades_used: number;
  live_trades_used: number;
  trades_remaining: number;
  nancy_state: string;
  drawdown_mode: string;
  market_status: string;
  market_session: MarketSessionStatus;
  open_positions: number;
  completed_trades: number;
  rejected_opportunities: number;
  risk_events: string[];
  limitations: string[];
  last_action: string;
  options_data_available: boolean;
  historical_data_source: string;
  opportunity_accounting: OpportunityAccounting;
};

type ReplayReport = {
  session_id: string;
  replay_date: string;
  starting_balance: number;
  ending_balance: number;
  profit_loss: number;
  realized_pnl: number;
  unrealized_pnl: number;
  fees: number;
  slippage: number;
  return_pct: number;
  number_of_trades: number;
  winners: number;
  losers: number;
  win_rate: number | null;
  average_winner: number | null;
  average_loser: number | null;
  expectancy: number | null;
  max_drawdown: number;
  profit_factor: number | null;
  strategies_used: Record<string, number>;
  rejected_opportunities: number;
  high_conviction_trades: number;
  biggest_winner: Record<string, unknown> | null;
  biggest_loser: Record<string, unknown> | null;
  estimated_slippage: number;
  completed_trade_ledger: CompletedTradeLedgerEntry[];
  reconciliation: PerformanceReconciliation | null;
  opportunity_accounting: OpportunityAccounting;
  limitations: string[];
};

type ValidationStatus =
  | "INSUFFICIENT DATA"
  | "TESTING"
  | "FAILED"
  | "PROMISING"
  | "PAPER VALIDATION REQUIRED"
  | "LIVE VALIDATION READY"
  | "INVALID DATA QUALITY"
  | "OFFICIAL_VALIDATION_INVALID"
  | "RESEARCH REPLAY - NOT OFFICIAL VALIDATION";

type ValidationMode =
  | "blind_historical"
  | "walk_forward"
  | "final_holdout"
  | "basic_vs_full_ab"
  | "real_time_paper";

type ValidationPartition = "TRAIN" | "VALIDATION" | "OUT_OF_SAMPLE" | "FINAL_HOLDOUT";

type DataQualityReport = {
  real_historical_data: boolean;
  missing_bars: number;
  missing_quotes: number;
  missing_option_chains: number;
  stale_records: number;
  unavailable_news: number;
  unavailable_sec_filings: number;
  unavailable_macro: number;
  data_gaps: number;
  corrupt_records: number;
  substitutions_modeling: string[];
  future_leakage_events: number;
  metrics_reconciled: boolean;
  reconciliation_error: number;
  invalid: boolean;
  notes: string[];
};

type OutlierDependencyReport = {
  total_profit: number;
  largest_trade_profit: number;
  largest_trade_dependency_pct: number;
  without_top_1_winner: number;
  without_top_3_winners: number;
  without_high_conviction_trades: number;
  highly_dependent: boolean;
  notes: string[];
};

type ValidationPerformanceMetrics = {
  starting_balance: number;
  ending_balance: number;
  net_pnl: number;
  return_pct: number;
  realized_pnl: number;
  unrealized_pnl: number;
  total_trades: number;
  winning_trades: number;
  losing_trades: number;
  breakeven_trades: number;
  win_rate: number | null;
  average_winner: number | null;
  average_loser: number | null;
  largest_winner: number | null;
  largest_loser: number | null;
  expectancy_per_trade: number | null;
  profit_factor: number | null;
  sharpe_ratio: number | null;
  sortino_ratio: number | null;
  maximum_drawdown: number;
  maximum_drawdown_pct: number;
  average_drawdown: number;
  recovery_time_periods: number | null;
  consecutive_wins: number;
  consecutive_losses: number;
  average_holding_period_seconds: number | null;
  average_exposure: number;
  estimated_slippage: number;
  fees: number;
  rejected_opportunities: number;
  canceled_orders: number;
  skipped_opportunities: number;
  failed_high_conviction_candidates: number;
  high_conviction_performance: Record<string, number>;
  normal_turbo_performance: Record<string, number>;
  stock_performance: Record<string, number>;
  options_performance: Record<string, number>;
  long_performance: Record<string, number>;
  short_bearish_performance: Record<string, number>;
  performance_by_strategy: Record<string, number>;
  performance_by_market_regime: Record<string, number>;
  performance_by_time_of_day: Record<string, number>;
  performance_by_opportunity_score_bucket: Record<string, number>;
  completed_trade_ledger: CompletedTradeLedgerEntry[];
  reconciliation: PerformanceReconciliation | null;
  opportunity_accounting: OpportunityAccounting;
};

type ValidationDailyResult = {
  replay_date: string;
  starting_balance: number;
  ending_balance: number;
  pnl: number;
  trades: number;
  rejected_opportunities: number;
  market_regime: string;
  data_quality: DataQualityReport;
};

type ValidationThresholds = {
  min_completed_trades: number;
  max_drawdown_pct: number;
  min_profit_factor: number;
  min_expectancy: number;
  max_top_trade_dependency_pct: number;
  min_profitable_regimes: number;
  paper_expectancy_tolerance_pct: number;
};

type ValidationRunResult = {
  run_id: string;
  run_number: number;
  mode: ValidationMode;
  partition: ValidationPartition;
  label: string;
  status: ValidationStatus;
  validation_config_id: string;
  official: boolean;
  anti_cherry_picking_passed: boolean;
  start_date: string;
  end_date: string;
  generated_at: string;
  simulated_start: string | null;
  simulated_end: string | null;
  market_regime: string;
  current_balance: number;
  metrics: ValidationPerformanceMetrics;
  data_quality: DataQualityReport;
  outlier_dependency: OutlierDependencyReport;
  strategy_contribution: Record<string, number>;
  regime_breakdown: Record<string, number>;
  daily_results: ValidationDailyResult[];
  failure_reasons: string[];
  thresholds: ValidationThresholds;
};

type WalkForwardWindowResult = {
  window_id: string;
  train_start: string;
  train_end: string;
  validation_start: string;
  validation_end: string;
  train_result: ValidationRunResult;
  validation_result: ValidationRunResult;
};

type WalkForwardValidationResult = {
  run_id: string;
  validation_config_id: string;
  status: ValidationStatus;
  windows: WalkForwardWindowResult[];
  aggregate_validation_metrics: ValidationPerformanceMetrics;
  failure_reasons: string[];
};

type BasicVsFullMarketComparisonResult = {
  run_id: string;
  validation_config_id: string;
  basic_result: ValidationRunResult;
  full_market_result: ValidationRunResult;
  estimated_subscription_cost: number;
  opportunities_detected_delta: number;
  trades_executed_delta: number;
  average_execution_quality_delta: number;
  options_visibility_delta: number;
  pnl_delta: number;
  drawdown_delta: number;
  expectancy_delta: number;
  full_market_net_advantage: number;
  conclusion: string;
};

type LiveValidationReadinessReport = {
  status: ValidationStatus;
  historical_validation_passed: boolean;
  paper_validation_passed: boolean;
  sufficient_sample: boolean;
  live_gate_still_required: boolean;
  message: string;
  checks: HealthCheck[];
};

type MarketSessionStatus = {
  session: string;
  label: string;
  is_open: boolean;
  orders_allowed: boolean;
  extended_hours_supported: boolean;
  is_holiday: boolean;
  early_close: boolean;
  timezone: string;
  as_of_america_new_york: string;
  regular_open?: string | null;
  regular_close?: string | null;
  timestamp: string;
};

type ScannerMetrics = {
  symbols_scanned: number;
  raw_strategy_signals: number;
  qualified_symbols: number;
  approved: number;
  watching: number;
  rejected: number;
  stale: number;
  generated_at: string;
};

type ScannerSnapshot = {
  opportunities: Opportunity[];
  metrics: ScannerMetrics;
  market_session: MarketSessionStatus;
  nancy_state: string;
};

type JournalEntry = {
  id: string;
  timestamp: string;
  ticker: string;
  side: string;
  setup_type: string;
  decision: string;
  opportunity_score: number;
  confidence: number;
  high_conviction: boolean;
  actual_fill: Record<string, unknown>;
  rejection_reasons: string[];
  approval_reasons: string[];
  management_actions: Array<Record<string, unknown>>;
  exit: Record<string, unknown>;
  realized_pnl: number;
  pnl_pct: number;
};

type Analytics = {
  sample_size: number;
  insufficient_sample: boolean;
  win_rate: number | null;
  loss_rate: number | null;
  average_winner: number | null;
  average_loser: number | null;
  win_loss_ratio: number | null;
  profit_factor: number | null;
  expectancy: number | null;
  max_drawdown: number | null;
  current_drawdown: number | null;
  average_trade_duration_seconds: number | null;
  trades_by_setup: Record<string, number>;
  performance_by_setup: Record<string, number>;
  performance_by_opportunity_score_range: Record<string, number>;
  performance_by_confidence: Record<string, number>;
  normal_vs_high_conviction: Record<string, Record<string, number>>;
  rejected_opportunities: { total: number; by_reason: Record<string, number> };
};

type EquityPoint = {
  timestamp: string;
  equity: number;
  realized_pnl: number;
  unrealized_pnl: number;
};

type ActionNotice = {
  tone: "success" | "warning" | "info";
  message: string;
};

type DashboardData = {
  status: SystemStatus | null;
  account: Account | null;
  risk: Risk | null;
  opportunities: Opportunity[];
  positions: Position[];
  orders: Order[];
  strategies: Strategy[];
  paperSession: PaperSession | null;
  replayStatus: ReplayStatus | null;
  replaySnapshot: ScannerSnapshot | null;
  replayPositions: Position[];
  replayOrders: Order[];
  replayJournal: JournalEntry[];
  replayReport: ReplayReport | null;
  replayEquityCurve: EquityPoint[];
  scannerSnapshot: ScannerSnapshot | null;
  journal: JournalEntry[];
  analytics: Analytics | null;
  equityCurve: EquityPoint[];
  validationRuns: ValidationRunResult[];
  latestValidationRun: ValidationRunResult | null;
  liveReadiness: LiveValidationReadinessReport | null;
};

const emptyData: DashboardData = {
  status: null,
  account: null,
  risk: null,
  opportunities: [],
  positions: [],
  orders: [],
  strategies: [],
  paperSession: null,
  replayStatus: null,
  replaySnapshot: null,
  replayPositions: [],
  replayOrders: [],
  replayJournal: [],
  replayReport: null,
  replayEquityCurve: [],
  scannerSnapshot: null,
  journal: [],
  analytics: null,
  equityCurve: [],
  validationRuns: [],
  latestValidationRun: null,
  liveReadiness: null
};

const navItems: Array<{ label: string; icon: LucideIcon; target: string }> = [
  { label: "Home", icon: Activity, target: "home" },
  { label: "Practice", icon: CalendarClock, target: "practice" },
  { label: "Scanner", icon: Radar, target: "scanner" },
  { label: "Positions", icon: WalletCards, target: "positions" },
  { label: "Orders", icon: SquareStack, target: "orders" },
  { label: "Charts", icon: LineChart, target: "charts" },
  { label: "Strategies", icon: Brain, target: "strategies" },
  { label: "News", icon: Bell, target: "catalysts" },
  { label: "Risk", icon: ShieldAlert, target: "risk" },
  { label: "Performance", icon: BarChart3, target: "performance" },
  { label: "Lab", icon: DatabaseZap, target: "validation" },
  { label: "Journal", icon: SquareStack, target: "journal" },
  { label: "Settings", icon: SlidersHorizontal, target: "settings" }
];

function money(value: number | undefined) {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(value ?? 0);
}

function pct(value: number | null | undefined) {
  if (value === null || value === undefined) return "Insufficient data";
  return `${(value * 100).toFixed(1)}%`;
}

function numberOrSample(value: number | null | undefined, digits = 2) {
  if (value === null || value === undefined) return "Insufficient data";
  return value.toFixed(digits);
}

function compact(value: number | undefined) {
  return new Intl.NumberFormat("en-US", { notation: "compact" }).format(value ?? 0);
}

function ageText(seconds: number | undefined) {
  if (seconds === undefined) return "--";
  if (seconds < 60) return `${seconds.toFixed(0)}s`;
  return `${(seconds / 60).toFixed(1)}m`;
}

function titleCase(value: string | undefined) {
  return (value ?? "--")
    .replaceAll("_", " ")
    .replaceAll("-", " ")
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

function classForRisk(score: number | undefined) {
  if ((score ?? 100) >= 85) return "danger";
  if ((score ?? 100) >= 70) return "warning";
  if ((score ?? 100) >= 50) return "caution";
  return "good";
}

function dateTimeText(value: string | null | undefined) {
  if (!value) return "--";
  return new Date(value).toLocaleString();
}

function moneyOrSample(value: number | null | undefined) {
  if (value === null || value === undefined) return "Insufficient data";
  return money(value);
}

function positiveClass(value: number | undefined) {
  if ((value ?? 0) > 0) return "text-good";
  if ((value ?? 0) < 0) return "text-danger";
  return undefined;
}

function describeAction(label: string, result: unknown): ActionNotice {
  const payload = result && typeof result === "object" ? (result as Record<string, unknown>) : {};
  const actionName = typeof payload.action === "string" ? payload.action : null;

  if (label === "paper cycle") {
    if (actionName === "tick") {
      const entries = Array.isArray(payload.entries) ? payload.entries.length : 0;
      return { tone: "success", message: `Paper cycle complete; ${entries} entry decisions processed.` };
    }
    if (actionName === "submitted") {
      const order = payload.order as Record<string, unknown> | undefined;
      return {
        tone: "success",
        message: `Paper cycle submitted ${String(order?.symbol ?? "an order")}.`
      };
    }
    if (actionName === "blocked" || actionName === "skipped" || actionName === "wait") {
      return {
        tone: "warning",
        message: `Paper cycle ${actionName}: ${String(payload.reason ?? "Nancy stayed out.")}`
      };
    }
  }

  if (label === "halt") {
    return { tone: "warning", message: "New trading halted and entry orders canceled." };
  }

  if (label === "resume") {
    return { tone: "success", message: "Nancy is ready again." };
  }

  if (label === "pause") {
    return { tone: "info", message: "Nancy is paused." };
  }

  if (label === "reduce risk") {
    return { tone: "warning", message: "Risk reduced and unused entry orders canceled." };
  }

  if (label === "full market") {
    const status = typeof payload.status_label === "string" ? payload.status_label : "checked";
    return { tone: status === "Active" ? "success" : "warning", message: `Full Market ${status}.` };
  }

  if (label === "basic data") {
    return { tone: "success", message: "Basic data mode active." };
  }

  if (label === "backtest") {
    const trades = typeof payload.trades === "number" ? payload.trades : 0;
    return { tone: "success", message: `Backtest complete with ${trades} paper trades.` };
  }

  if (label.startsWith("validation")) {
    const status = typeof payload.status === "string" ? payload.status : "recorded";
    const metrics = payload.metrics as Record<string, unknown> | undefined;
    const trades = typeof metrics?.total_trades === "number" ? metrics.total_trades : null;
    const tone: ActionNotice["tone"] = status.includes("FAILED") || status.includes("INVALID") ? "warning" : "success";
    return {
      tone,
      message: trades === null ? `Validation ${status}.` : `Validation ${status}; ${trades} completed trades measured.`
    };
  }

  if (label === "walk forward") {
    const status = typeof payload.status === "string" ? payload.status : "recorded";
    const windows = Array.isArray(payload.windows) ? payload.windows.length : 0;
    return { tone: windows ? "success" : "warning", message: `Walk-forward ${status}; ${windows} window(s) tested.` };
  }

  if (label === "basic vs full") {
    const conclusion = typeof payload.conclusion === "string" ? payload.conclusion : "comparison recorded";
    const advantage = typeof payload.full_market_net_advantage === "number" ? money(payload.full_market_net_advantage) : "--";
    return { tone: "info", message: `Basic vs Full: ${conclusion}. Net advantage ${advantage}.` };
  }

  if (label === "paper validation") {
    return { tone: "success", message: "Formal $2,000 paper validation started. Live trading remains locked." };
  }

  if (label === "start session") {
    return { tone: "success", message: "Autonomous paper session is running." };
  }

  if (label === "stop session") {
    return { tone: "info", message: "Paper session stopped and EOD report generated." };
  }

  if (label === "tick") {
    const entries = Array.isArray(payload.entries) ? payload.entries.length : 0;
    return { tone: "success", message: `Autonomous tick complete; ${entries} entry decisions processed.` };
  }

  if (label.startsWith("replay")) {
    if (label === "replay start") {
      return { tone: "success", message: "Replay Practice session started." };
    }
    if (label === "replay tick") {
      const entries = Array.isArray(payload.entries) ? payload.entries.length : 0;
      return { tone: "success", message: `Replay tick complete; ${entries} historical entry decisions processed.` };
    }
    if (label === "replay halt") {
      return { tone: "warning", message: "Replay Practice halted. No new simulated orders will be placed." };
    }
    if (label === "replay reduce risk") {
      return { tone: "warning", message: "Replay Practice risk reduced." };
    }
    return { tone: "info", message: "Replay Practice action complete." };
  }

  return { tone: "success", message: "Action complete." };
}

export default function Home() {
  const [data, setData] = useState<DashboardData>(emptyData);
  const [busyAction, setBusy] = useState<string | null>(null);
  const [connectionRequired, setConnectionRequired] = useState(false);
  const [operatorToken, setTokenInput] = useState("");
  const [authenticated, setAuthenticated] = useState(false);
  const busy = connectionRequired ? "connection required" : busyAction;
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<ActionNotice | null>(null);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [selectedSymbol, setSelectedSymbol] = useState<string | null>(null);
  const [replayDate, setReplayDate] = useState("2026-03-09");
  const [replayBalance, setReplayBalance] = useState("2000");
  const [replaySpeed, setReplaySpeed] = useState<ReplaySpeed>("1x");
  const [validationStart, setValidationStart] = useState("2026-03-09");
  const [validationEnd, setValidationEnd] = useState("2026-03-13");
  const [validationBalance, setValidationBalance] = useState("2000");
  const [validationTickMinutes, setValidationTickMinutes] = useState("60");
  const [validationMaxSessions, setValidationMaxSessions] = useState("2");
  const [validationCost, setValidationCost] = useState("0");
  const [lastValidationResult, setLastValidationResult] = useState<ValidationRunResult | null>(null);
  const [lastWalkForwardResult, setLastWalkForwardResult] = useState<WalkForwardValidationResult | null>(null);
  const [lastComparisonResult, setLastComparisonResult] = useState<BasicVsFullMarketComparisonResult | null>(null);

  const refresh = useCallback(async () => {
    setError(null);
    // Verify the connection before requesting the rest of the dashboard.
    const status = await api<SystemStatus>("/api/status");
    const [
      account,
      risk,
      scannerSnapshot,
      positions,
      orders,
      strategyPayload,
      paperSession,
      replayStatus,
      replaySnapshot,
      replayPositions,
      replayOrders,
      replayJournal,
      replayReport,
      replayEquityCurve,
      journal,
      analytics,
      equityCurve,
      validationRuns,
      latestValidationRun,
      liveReadiness
    ] =
      await Promise.all([
        api<Account>("/api/account"),
        api<Risk>("/api/risk"),
        api<ScannerSnapshot>("/api/scanner/snapshot?limit=60"),
        api<Position[]>("/api/positions"),
        api<Order[]>("/api/orders"),
        api<{ strategies: Strategy[] }>("/api/strategies"),
        api<PaperSession>("/api/paper-session/status"),
        api<ReplayStatus>("/api/replay/status"),
        api<ScannerSnapshot>("/api/replay/snapshot?limit=20"),
        api<Position[]>("/api/replay/positions"),
        api<Order[]>("/api/replay/orders"),
        api<JournalEntry[]>("/api/replay/journal?limit=40"),
        api<ReplayReport | null>("/api/replay/report"),
        api<EquityPoint[]>("/api/replay/equity-curve"),
        api<JournalEntry[]>("/api/journal?limit=40"),
        api<Analytics>("/api/analytics"),
        api<EquityPoint[]>("/api/analytics/equity-curve"),
        api<ValidationRunResult[]>("/api/validation/runs?limit=12"),
        api<ValidationRunResult | null>("/api/validation/runs/latest"),
        api<LiveValidationReadinessReport>("/api/validation/live-readiness")
      ]);
    setData({
      status,
      account,
      risk,
      opportunities: scannerSnapshot.opportunities,
      positions,
      orders,
      strategies: strategyPayload.strategies,
      paperSession,
      replayStatus,
      replaySnapshot,
      replayPositions,
      replayOrders,
      replayJournal,
      replayReport,
      replayEquityCurve,
      scannerSnapshot,
      journal,
      analytics,
      equityCurve,
      validationRuns,
      latestValidationRun,
      liveReadiness
    });
    setLastUpdated(new Date());
  }, []);

  const reportError = useCallback((err: unknown) => {
    if (err instanceof ConnectionChangedError) return;
    setError(err instanceof Error ? err.message : "Nancy's API is unavailable.");
    if (err instanceof ApiError && err.status === 401) {
      setOperatorToken(null);
      setAuthenticated(false);
      setConnectionRequired(true);
      setData(emptyData);
      setLastUpdated(null);
    }
  }, []);

  useEffect(() => {
    if (connectionRequired) return;
    refresh().catch(reportError);
    const id = window.setInterval(() => refresh().catch(reportError), 30000);
    return () => window.clearInterval(id);
  }, [refresh, reportError, connectionRequired]);

  async function connect() {
    setBusy("connect");
    setOperatorToken(operatorToken);
    setTokenInput("");
    try {
      await refresh();
      setAuthenticated(true);
      setConnectionRequired(false);
      setNotice({ tone: "success", message: "Connected to Nancy's protected API." });
    } catch (err) {
      setOperatorToken(null);
      reportError(err);
    } finally {
      setBusy(null);
    }
  }

  function disconnect() {
    setOperatorToken(null);
    setAuthenticated(false);
    setConnectionRequired(true);
    setData(emptyData);
    setLastUpdated(null);
    setNotice(null);
    setError(null);
  }

  const top = data.opportunities[0];
  const selectedOpportunity =
    data.opportunities.find((item) => item.symbol === selectedSymbol) ?? top ?? null;
  const scannerMetrics = data.scannerSnapshot?.metrics;
  const replayActive = !!data.replayStatus?.session_id && data.replayStatus.state !== "stopped";
  const replayRunning = replayActive && data.replayStatus?.state === "running";
  const nancyState = replayActive
    ? data.replayStatus?.nancy_state ?? "WATCHING"
    : data.status?.nancy_state ?? data.paperSession?.nancy_state ?? "WATCHING";
  const paperMarketSession = data.scannerSnapshot?.market_session ?? data.paperSession?.market_session;
  const marketSession = replayActive
    ? data.replayStatus?.market_session ?? paperMarketSession
    : paperMarketSession;
  const marketLabel = marketSession?.label ?? "MARKET CHECK";
  const paperTradesUsed =
    data.status?.paper_trades_used ?? data.paperSession?.paper_trades_used ?? data.paperSession?.trades_today ?? 0;
  const replayTradesUsed =
    data.status?.replay_trades_used ?? data.replayStatus?.replay_trades_used ?? data.replayStatus?.trades_today ?? 0;
  const activeTradesUsed = replayActive ? replayTradesUsed : paperTradesUsed;
  const activeAccountLabel = replayActive ? "Replay Account" : "Paper Account";
  const activeAccountValue = replayActive ? data.replayStatus?.current_equity : data.account?.equity;
  const activeAccountNote = replayActive
    ? `REPLAY ACCOUNT | start ${money(data.replayStatus?.starting_equity)} | P/L ${money(data.replayStatus?.daily_pnl)} | PAPER ACCOUNT ${money(data.account?.equity)}`
    : `PAPER ACCOUNT | Cash ${money(data.account?.cash)} | BP ${money(data.account?.buying_power)} | R ${money(data.account?.realized_pnl)} / U ${money(data.account?.unrealized_pnl)} | Day ${money(data.account?.day_pnl)}`;
  const replayAccounting =
    data.replayStatus?.opportunity_accounting ?? data.replayReport?.opportunity_accounting;
  const replayOpportunities = data.replaySnapshot?.opportunities ?? [];
  const replayReport = data.replayReport;
  const healthyChecks = useMemo(
    () => data.status?.checks.filter((check) => check.ok).length ?? 0,
    [data.status]
  );
  const currentValidationRun = lastValidationResult ?? data.latestValidationRun;
  const currentValidationMetrics = currentValidationRun?.metrics;
  const validationStartingBalance = Number(validationBalance) || 2000;
  const validationTick = Math.min(60, Math.max(1, Number(validationTickMinutes) || 60));
  const validationMaxSessionsValue = parsePositiveIntegerOrNull(validationMaxSessions);

  function baseValidationRequest(mode: ValidationMode, label: string) {
    return {
      start_date: validationStart,
      end_date: validationEnd,
      starting_balance: validationStartingBalance,
      official: true,
      partition: mode === "final_holdout" ? "FINAL_HOLDOUT" : "OUT_OF_SAMPLE",
      mode,
      data_mode: "basic",
      deterministic_seed: 42,
      tick_minutes: validationTick,
      max_sessions: validationMaxSessionsValue,
      label
    };
  }

  async function action(label: string, run: () => Promise<unknown>) {
    setBusy(label);
    setError(null);
    setNotice(null);
    try {
      const result = await run();
      await refresh();
      setNotice(describeAction(label, result));
    } catch (err) {
      reportError(err);
    } finally {
      setBusy(null);
    }
  }

  function scrollToSection(target: string) {
    document.getElementById(target)?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  return (
    <main className="app-shell" id="home">
      <aside className="rail" aria-label="Primary navigation">
        <div className="brand-mark">N</div>
        {navItems.map(({ label, icon: Icon, target }) => (
          <button
            key={label}
            className="rail-button"
            title={label}
            onClick={() => scrollToSection(target)}
          >
            <Icon size={20} />
            <span>{label}</span>
          </button>
        ))}
      </aside>

      <section className="workspace">
        <header className="topbar">
          <div>
            <p className="eyebrow">Full Nancy</p>
            <h1>Trading Command Center</h1>
          </div>
          <div className="mode-stack" aria-label="Current operating modes">
            <span className={`pill ${data.status?.trading_mode === "live" ? "danger" : replayActive ? "replay" : "paper"}`}>
              {data.status?.trading_mode === "live"
                ? "LIVE"
                : replayActive
                  ? "REPLAY PRACTICE MODE"
                  : "PAPER MODE"}
            </span>
            <span className="pill data">{data.status?.market_data.mode === "full_market" ? "FULL MARKET" : "BASIC DATA"}</span>
            {nancyState !== marketLabel ? (
              <span className={`pill ${nancyState === "HALTED" || nancyState === "DATA STALE" ? "danger" : nancyState === "MARKET CLOSED" ? "warning" : "good"}`}>
                {nancyState}
              </span>
            ) : null}
            <span className={`pill ${marketSession?.orders_allowed ? "good" : "warning"}`}>
              {marketLabel}
            </span>
            <span className={`pill ${data.status?.engine_state === "ready" ? "good" : "warning"}`}>
              {data.status?.engine_state?.toUpperCase() ?? "STARTING"}
            </span>
          </div>
        </header>

        <section className="connection-panel" aria-label="API connection">
          <div>
            <strong>{authenticated ? "Operator connected" : connectionRequired ? "Operator connection required" : "API connection"}</strong>
            <p>{authenticated ? "The token is held in memory until you disconnect or reload." : "If your backend requires a token, enter it here. It is never saved in browser storage."}</p>
          </div>
          {authenticated ? (
            <button onClick={disconnect} disabled={!!busyAction}>Disconnect</button>
          ) : (
            <form onSubmit={(event) => { event.preventDefault(); void connect(); }}>
              <label htmlFor="operator-token">Operator API token</label>
              <input id="operator-token" type="password" autoComplete="off" value={operatorToken} onChange={(event) => setTokenInput(event.target.value)} />
              <button type="submit" disabled={!!busyAction || !operatorToken.trim()}>{busyAction === "connect" ? "Connecting" : "Connect"}</button>
            </form>
          )}
        </section>

        <section className="control-strip" aria-label="Trading controls">
          <button
            title="Start autonomous paper session"
            onClick={() => action("start session", () => api("/api/paper-session/start", { method: "POST" }))}
            disabled={!!busy}
          >
            <Activity size={18} />
            {busy === "start session" ? "Starting" : "Start"}
          </button>
          <button
            title="Run one autonomous paper-session tick"
            onClick={() => action("tick", () => api("/api/paper-session/tick", { method: "POST" }))}
            disabled={!!busy}
          >
            <RefreshCw size={18} />
            {busy === "tick" ? "Ticking" : "Tick"}
          </button>
          <button
            title="Stop paper session and generate EOD report"
            onClick={() =>
              action("stop session", () =>
                api("/api/paper-session/stop", {
                  method: "POST",
                  body: JSON.stringify({ generate_report: true })
                })
              )
            }
            disabled={!!busy}
          >
            <CalendarClock size={18} />
            {busy === "stop session" ? "Stopping" : "Stop"}
          </button>
          <button
            title="Pause Nancy"
            onClick={() => action("pause", () => api("/api/trading/pause", { method: "POST" }))}
            disabled={!!busy}
          >
            <Pause size={18} />
            {busy === "pause" ? "Pausing" : "Pause"}
          </button>
          <button
            title="Resume Nancy"
            onClick={() => action("resume", () => api("/api/trading/resume", { method: "POST" }))}
            disabled={!!busy}
          >
            <Play size={18} />
            {busy === "resume" ? "Resuming" : "Resume"}
          </button>
          <button
            title="Run one paper trading cycle"
            onClick={() => action("paper cycle", () => api("/api/trading/paper-cycle", { method: "POST" }))}
            disabled={!!busy}
          >
            <Target size={18} />
            {busy === "paper cycle" ? "Running" : "Paper Cycle"}
          </button>
          <button
            title="Reduce risk"
            onClick={() => action("reduce risk", () => api("/api/trading/reduce-risk", { method: "POST" }))}
            disabled={!!busy}
          >
            <Gauge size={18} />
            {busy === "reduce risk" ? "Reducing" : "Reduce Risk"}
          </button>
          <button
            className="emergency"
            title="Emergency stop"
            onClick={() =>
              action("halt", () =>
                api("/api/trading/emergency-stop", {
                  method: "POST",
                  body: JSON.stringify({ exit_positions: false })
                })
              )
            }
            disabled={!!busy}
          >
            <Siren size={18} />
            {busy === "halt" ? "Halting" : "Halt"}
          </button>
          <button
            title="Refresh dashboard"
            onClick={() => action("refresh", refresh)}
            disabled={!!busy}
          >
            <RefreshCw size={18} />
            {busy === "refresh" ? "Refreshing" : "Refresh"}
          </button>
        </section>

        {error ? (
          <div className="banner error" role="alert">
            <AlertTriangle size={18} />
            <span>{error}</span>
          </div>
        ) : null}

        {notice ? (
          <div className={`banner ${notice.tone}`} role="status">
            <CheckCircle2 size={18} />
            <span>{notice.message}</span>
          </div>
        ) : null}

        <section className="practice-panel panel-anchor" id="practice" aria-label="Replay Practice controls">
          <div className="practice-header">
            <div>
              <p className="eyebrow">Practice / Replay</p>
              <h2>REPLAY PRACTICE MODE</h2>
            </div>
            <span className={`pill ${replayRunning ? "good" : replayActive ? "warning" : "data"}`}>
              {titleCase(data.replayStatus?.state ?? "stopped")}
            </span>
          </div>

          <div className="practice-controls">
            <label>
              <span>Historical Date</span>
              <input type="date" value={replayDate} onChange={(event) => setReplayDate(event.target.value)} />
            </label>
            <label>
              <span>Starting Balance</span>
              <input
                type="number"
                min="100"
                step="100"
                value={replayBalance}
                onChange={(event) => setReplayBalance(event.target.value)}
              />
            </label>
            <label>
              <span>Replay Speed</span>
              <select value={replaySpeed} onChange={(event) => setReplaySpeed(event.target.value as ReplaySpeed)}>
                <option value="1x">1x</option>
                <option value="5x">5x</option>
                <option value="20x">20x</option>
                <option value="instant">Instant</option>
              </select>
            </label>
            <button
              title="Start Replay Practice"
              onClick={() =>
                action("replay start", () =>
                  api("/api/replay/start", {
                    method: "POST",
                    body: JSON.stringify({
                      replay_date: replayDate,
                      starting_balance: Number(replayBalance) || 2000,
                      speed: replaySpeed
                    })
                  })
                )
              }
              disabled={!!busy || !replayDate}
            >
              <Play size={18} />
              {busy === "replay start" ? "Starting" : "Start Practice"}
            </button>
          </div>

          <div className="practice-actions">
            <button title="Pause Replay" onClick={() => action("replay pause", () => api("/api/replay/pause", { method: "POST" }))} disabled={!!busy || !replayActive}>
              <Pause size={18} />
              Pause
            </button>
            <button title="Resume Replay" onClick={() => action("replay resume", () => api("/api/replay/resume", { method: "POST" }))} disabled={!!busy || !replayActive}>
              <Play size={18} />
              Resume
            </button>
            <button title="Step one replay minute" onClick={() => action("replay tick", () => api("/api/replay/tick", { method: "POST" }))} disabled={!!busy || !replayActive}>
              <RefreshCw size={18} />
              Step / Tick
            </button>
            <button
              title="Stop Replay"
              onClick={() =>
                action("replay stop", () =>
                  api("/api/replay/stop", {
                    method: "POST",
                    body: JSON.stringify({ generate_report: true })
                  })
                )
              }
              disabled={!!busy || !replayActive}
            >
              <CalendarClock size={18} />
              Stop
            </button>
            <button title="Restart replay day" onClick={() => action("replay restart", () => api("/api/replay/restart-day", { method: "POST" }))} disabled={!!busy || !replayActive}>
              <RefreshCw size={18} />
              Restart Day
            </button>
            <button title="Replay next trading day" onClick={() => action("replay next day", () => api("/api/replay/next-day", { method: "POST" }))} disabled={!!busy || !replayActive}>
              <ChevronRight size={18} />
              Next Day
            </button>
            <button title="Reduce replay risk" onClick={() => action("replay reduce risk", () => api("/api/replay/reduce-risk", { method: "POST" }))} disabled={!!busy || !replayActive}>
              <Gauge size={18} />
              Reduce Risk
            </button>
            <button className="emergency" title="Halt Replay" onClick={() => action("replay halt", () => api("/api/replay/halt", { method: "POST" }))} disabled={!!busy || !replayActive}>
              <Siren size={18} />
              Halt
            </button>
          </div>

          <div className="practice-grid">
            <div className="limit-list">
              <Limit label="Historical date" value={data.replayStatus?.replay_date ?? replayDate} />
              <Limit label="Simulated clock" value={data.replayStatus?.simulated_clock ? new Date(data.replayStatus.simulated_clock).toLocaleString() : "--"} />
              <Limit label="Replay speed" value={data.replayStatus?.speed ?? replaySpeed} />
              <Limit label="Nancy state" value={data.replayStatus?.nancy_state ?? "--"} />
              <Limit label="Market status" value={data.replayStatus?.market_status ?? "--"} />
              <Limit label="Historical data" value={data.replayStatus?.historical_data_source ?? "--"} />
            </div>
            <div className="limit-list">
              <Limit label="Starting equity" value={money(data.replayStatus?.starting_equity ?? Number(replayBalance))} />
              <Limit label="Current equity" value={money(data.replayStatus?.current_equity)} />
              <Limit label="Daily P/L" value={money(data.replayStatus?.daily_pnl)} />
              <Limit label="Replay trades used" value={`${data.replayStatus?.replay_trades_used ?? data.replayStatus?.trades_today ?? 0} / 4`} />
              <Limit label="Paper trades used" value={`${data.paperSession?.paper_trades_used ?? data.paperSession?.trades_today ?? 0} / 4`} />
              <Limit label="Open positions" value={`${data.replayPositions.length}`} />
            </div>
            <div className="limit-list">
              <Limit label="Risk mode" value={data.replayStatus?.drawdown_mode ?? "--"} />
              <Limit label="Composite rejected" value={`${replayAccounting?.composite_opportunities_rejected ?? data.replayStatus?.rejected_opportunities ?? 0}`} />
              <Limit label="Composite evaluated" value={`${replayAccounting?.composite_opportunities_evaluated ?? 0}`} />
              <Limit label="Raw detections" value={`${replayAccounting?.raw_strategy_detections ?? 0}`} />
              <Limit label="Suppressed signals" value={`${replayAccounting?.duplicate_correlated_signals_suppressed ?? 0}`} />
              <Limit label="Executed trades" value={`${replayAccounting?.executed_trades ?? data.replayStatus?.completed_trades ?? 0}`} />
              <Limit label="Options data" value={data.replayStatus?.options_data_available ? "Available" : "Unavailable"} />
            </div>
          </div>

          <div className="practice-subgrid">
            <div>
              <PanelHeader icon={Radar} title="Replay Opportunities" action={`${replayOpportunities.length} shown`} />
              <div className="table-list">
                {replayOpportunities.slice(0, 5).map((item) => (
                  <div className="table-row" key={`replay-${item.symbol}`}>
                    <span>{item.symbol}</span>
                    <span>{item.opportunity_score}</span>
                    <span>{titleCase(item.classification)}</span>
                    <span>{titleCase(item.approval_status)}</span>
                  </div>
                ))}
                {!replayOpportunities.length ? <EmptyState text="No replay opportunities loaded." /> : null}
              </div>
            </div>
            <div>
              <PanelHeader icon={WalletCards} title="Replay Positions" action={`${data.replayPositions.length} open`} />
              <div className="table-list">
                {data.replayPositions.slice(0, 5).map((position) => (
                  <div className="table-row" key={`replay-position-${position.symbol}`}>
                    <span>{position.symbol}</span>
                    <span>{position.qty}</span>
                    <span>{money(position.market_price)}</span>
                    <span className={position.unrealized_pnl >= 0 ? "text-good" : "text-danger"}>{money(position.unrealized_pnl)}</span>
                  </div>
                ))}
                {!data.replayPositions.length ? <EmptyState text="No replay positions." /> : null}
              </div>
            </div>
          </div>

          {replayReport ? (
            <div className="replay-report">
              <PanelHeader icon={BarChart3} title="Replay Day Report" action={replayReport.replay_date} />
              <div className="report-grid">
                <Limit label="Start / End" value={`${money(replayReport.starting_balance)} / ${money(replayReport.ending_balance)}`} />
                <Limit label="P/L / Return" value={`${money(replayReport.profit_loss)} / ${(replayReport.return_pct * 100).toFixed(2)}%`} />
                <Limit label="Realized / Unrealized" value={`${money(replayReport.realized_pnl)} / ${money(replayReport.unrealized_pnl)}`} />
                <Limit label="Trades W/L" value={`${replayReport.number_of_trades} | ${replayReport.winners}/${replayReport.losers}`} />
                <Limit label="Win rate" value={pct(replayReport.win_rate)} />
                <Limit label="Avg W / Avg L" value={`${replayReport.average_winner == null ? "Insufficient data" : money(replayReport.average_winner)} / ${replayReport.average_loser == null ? "Insufficient data" : money(replayReport.average_loser)}`} />
                <Limit label="Expectancy" value={replayReport.expectancy == null ? "Insufficient data" : money(replayReport.expectancy)} />
                <Limit label="Profit factor" value={numberOrSample(replayReport.profit_factor)} />
                <Limit label="Max drawdown" value={money(replayReport.max_drawdown)} />
                <Limit label="High-Conviction" value={`${replayReport.high_conviction_trades}`} />
                <Limit label="Fees / Slippage" value={`${money(replayReport.fees)} / ${money(replayReport.estimated_slippage)}`} />
                <Limit label="Ledger reconciliation" value={replayReport.reconciliation?.reconciled ? "Reconciled" : "Needs review"} />
                <Limit label="Ledger / Reported P/L" value={`${money(replayReport.reconciliation?.ledger_net_pnl)} / ${money(replayReport.reconciliation?.reported_net_pnl)}`} />
              </div>
            </div>
          ) : null}

          {data.replayStatus?.limitations.length ? (
            <div className="blockers replay-limitations">
              {data.replayStatus.limitations.map((item) => (
                <span key={item}>{item}</span>
              ))}
            </div>
          ) : null}
        </section>

        <section className="metric-grid panel-anchor" aria-label="Account and risk summary">
          <Metric
            icon={WalletCards}
            label={activeAccountLabel}
            value={money(activeAccountValue)}
            note={activeAccountNote}
          />
          <Metric
            icon={Gauge}
            label="Risk"
            value={`${data.risk?.score ?? "--"} / 100`}
            note={`${data.risk?.level ?? "Loading"} | daily room ${money(data.risk?.daily_loss_remaining)} | exposure ${Math.round((data.risk?.concentration ?? 0) * 100)}% | DD ${money(data.account?.current_drawdown)} | next risk ${money(top?.risk_amount)}`}
            status={classForRisk(data.risk?.score)}
          />
          <Metric
            icon={TrendingUp}
            label={replayActive ? "Replay Trading" : "Paper Trading"}
            value={`${activeTradesUsed} / 4`}
            note={
              replayActive
                ? `Replay capacity ${data.replayStatus?.trades_remaining ?? 0} | Paper trades ${paperTradesUsed} / 4 | state ${nancyState}`
                : `Open positions ${data.positions.length} | remaining capacity ${data.paperSession?.trades_remaining ?? 0} | Replay trades ${replayTradesUsed} / 4`
            }
          />
          <Metric
            icon={DatabaseZap}
            label="Market / Data"
            value={marketSession?.label ?? "--"}
            note={`${data.status?.market_data.mode ?? "basic"} | NY ${marketSession?.as_of_america_new_york ? new Date(marketSession.as_of_america_new_york).toLocaleString() : "--"} | age ${ageText(top?.data_freshness.age_seconds)} | ${top?.data_freshness.stale ? "STALE" : "FRESH"}`}
            status={top?.data_freshness.stale ? "danger" : marketSession?.orders_allowed ? "good" : "warning"}
          />
        </section>

        <section className="main-grid">
          <article className="panel panel-anchor" id="session">
            <PanelHeader icon={Activity} title="Nancy Status" action={nancyState} />
            <div className="limit-list">
              <Limit label="Paper session" value={data.paperSession?.state ?? "--"} />
              <Limit label="Nancy state" value={nancyState} />
              <Limit label="Market status" value={marketSession?.label ?? data.paperSession?.market_status ?? "--"} />
              <Limit label="Session" value={titleCase(marketSession?.session)} />
              <Limit label="Paper trades used" value={`${paperTradesUsed} / 4`} />
              <Limit label="Replay trades used" value={`${replayTradesUsed} / 4`} />
              <Limit label="Drawdown mode" value={data.paperSession?.drawdown_mode ?? "--"} />
              <Limit label="Last action" value={data.paperSession?.last_action ?? "--"} />
              <Limit label="Paper mode" value="LIVE TRADING DISABLED" />
            </div>
          </article>

          <article className="panel scanner-panel panel-anchor" id="scanner">
            <PanelHeader
              icon={Radar}
              title="Top Opportunities"
              action={`${scannerMetrics?.qualified_symbols ?? 0} qualified`}
            />
            <div className="scanner-metrics" aria-label="Scanner metrics">
              <Limit label="Symbols Scanned" value={`${scannerMetrics?.symbols_scanned ?? 0}`} />
              <Limit label="Raw Strategy Signals" value={`${scannerMetrics?.raw_strategy_signals ?? 0}`} />
              <Limit label="Qualified Symbols" value={`${scannerMetrics?.qualified_symbols ?? 0}`} />
              <Limit label="Approved" value={`${scannerMetrics?.approved ?? 0}`} />
              <Limit label="Watching" value={`${scannerMetrics?.watching ?? 0}`} />
              <Limit label="Rejected" value={`${scannerMetrics?.rejected ?? 0}`} />
            </div>
            <div className="opportunity-list">
              {data.opportunities.slice(0, 8).map((item) => (
                <button
                  type="button"
                  className={`opportunity-row ${selectedOpportunity?.symbol === item.symbol ? "active" : ""}`}
                  key={item.symbol}
                  onClick={() => setSelectedSymbol(item.symbol)}
                  title={`Open ${item.symbol} opportunity detail`}
                >
                  <div className="symbol-block">
                    <strong>{item.symbol}</strong>
                    <span>{titleCase(item.direction)}</span>
                  </div>
                  <ScoreDial label="Comp" value={item.composite_opportunity_score} />
                  <ScoreDial label="Trend" value={item.trend_score} />
                  <ScoreDial label="Conf" value={item.confidence} />
                  <div className="row-thesis">
                    <span>{item.classification === "high-conviction" ? "High-Conviction" : titleCase(item.approval_status)}</span>
                    <small>
                      {item.independent_confirmation_count} independent confirmations | {item.raw_strategy_signal_count} raw signals
                      {item.conflicting_signals.length ? ` | ${item.conflicting_signals.length} conflict(s)` : ""}
                    </small>
                  </div>
                  <ChevronRight className="row-arrow" size={18} />
                </button>
              ))}
              {!data.opportunities.length ? <EmptyState text="No validated opportunities right now." /> : null}
            </div>
            {selectedOpportunity ? (
              <OpportunityDetail opportunity={selectedOpportunity} accountEquity={data.account?.equity ?? 0} />
            ) : null}
          </article>

          <article className="panel panel-anchor" id="risk">
            <PanelHeader icon={ShieldAlert} title="Risk Authority" action={data.risk?.level ?? "Loading"} />
            <div className="risk-card">
              <div className={`risk-number ${classForRisk(data.risk?.score)}`}>{data.risk?.score ?? "--"}</div>
              <div>
                <h2>{data.risk?.level ?? "Risk Meter"}</h2>
                <p>{data.risk?.correlation_note ?? "Evaluating portfolio concentration."}</p>
              </div>
            </div>
            <div className="limit-list">
              <Limit label="Daily loss room" value={money(data.risk?.daily_loss_remaining)} />
              <Limit label="Weekly drawdown room" value={money(data.risk?.weekly_drawdown_remaining)} />
              <Limit label="Monthly drawdown room" value={money(data.risk?.monthly_drawdown_remaining)} />
              <Limit label="Concentration" value={`${Math.round((data.risk?.concentration ?? 0) * 100)}%`} />
            </div>
            {data.risk?.blockers?.length ? (
              <div className="blockers">
                {data.risk.blockers.map((blocker) => (
                  <span key={blocker}>{blocker}</span>
                ))}
              </div>
            ) : null}
          </article>

          <article className="panel panel-anchor" id="positions">
            <PanelHeader icon={WalletCards} title="Positions" action={`${data.positions.length} open`} />
            <div className="table-list">
              {data.positions.map((position) => (
                <div className="table-row" key={position.symbol}>
                  <span>{position.symbol}</span>
                  <span>{position.qty}</span>
                  <span>{money(position.market_price)}</span>
                  <span className={position.unrealized_pnl >= 0 ? "text-good" : "text-danger"}>
                    {money(position.unrealized_pnl)}
                  </span>
                  <span>{position.current_management_action ?? "monitor"}</span>
                </div>
              ))}
              {!data.positions.length ? <EmptyState text="No open positions." /> : null}
            </div>
          </article>

          <article className="panel panel-anchor" id="orders">
            <PanelHeader icon={SquareStack} title="Orders" action={`${data.orders.length} total`} />
            <div className="table-list">
              {data.orders.slice(0, 6).map((order) => (
                <div className="table-row" key={order.id}>
                  <span>{order.symbol}</span>
                  <span>{order.side}</span>
                  <span>{order.qty}</span>
                  <span>{order.status}</span>
                </div>
              ))}
              {!data.orders.length ? <EmptyState text="No orders submitted." /> : null}
            </div>
          </article>

          <article className="panel strategy-panel panel-anchor" id="strategies">
            <PanelHeader icon={Brain} title="Adaptive Strategies" action={`${data.strategies.length} loaded`} />
            <div className="strategy-grid">
              {data.strategies.slice(0, 12).map((strategy) => (
                <div className="strategy-tile" key={strategy.name}>
                  <div>
                    <strong>{strategy.name}</strong>
                    <span>{strategy.enabled ? "Enabled" : "Paused"}</span>
                  </div>
                  <meter min={0} max={1.5} value={strategy.weight} />
                </div>
              ))}
            </div>
          </article>

          <article className="panel panel-anchor" id="charts">
            <PanelHeader icon={LineChart} title="Chart Snapshot" action={top?.symbol ?? "Waiting"} />
            <div className="limit-list">
              <Limit label="Last" value={money(top?.quote.last)} />
              <Limit label="Bid / Ask" value={top ? `${money(top.quote.bid)} / ${money(top.quote.ask)}` : "--"} />
              <Limit label="Volume" value={new Intl.NumberFormat("en-US", { notation: "compact" }).format(top?.quote.volume ?? 0)} />
              <Limit label="Chart Score" value={`${top?.chart_score ?? "--"}`} />
            </div>
          </article>

          <article className="panel panel-anchor" id="catalysts">
            <PanelHeader icon={Bell} title="Catalysts" action={top ? `${top.catalyst_score}` : "Waiting"} />
            <div className="limit-list">
              <Limit label="Top symbol" value={top?.symbol ?? "--"} />
              <Limit label="Strategy" value={top?.strategy ?? "--"} />
              <Limit label="Catalyst score" value={`${top?.catalyst_score ?? "--"}`} />
              <Limit label="Execution score" value={`${top?.execution_score ?? "--"}`} />
            </div>
          </article>

          <article className="panel panel-anchor" id="performance">
            <PanelHeader icon={BarChart3} title="Performance" action="Paper" />
            <div className="limit-list">
              <Limit label="Today" value={money(data.account?.day_pnl)} />
              <Limit label="This week" value={money(data.account?.week_pnl)} />
              <Limit label="This month" value={money(data.account?.month_pnl)} />
              <Limit label="Orders" value={`${data.orders.length}`} />
              <Limit label="Win rate" value={pct(data.analytics?.win_rate)} />
              <Limit label="Profit factor" value={numberOrSample(data.analytics?.profit_factor)} />
              <Limit label="Expectancy" value={data.analytics?.expectancy == null ? "Insufficient data" : money(data.analytics.expectancy)} />
              <Limit label="Max drawdown" value={money(data.analytics?.max_drawdown ?? 0)} />
            </div>
            <div className="equity-curve" aria-label="Equity curve">
              {data.equityCurve.length ? (
                data.equityCurve.slice(-24).map((point, index) => {
                  const min = Math.min(...data.equityCurve.map((item) => item.equity));
                  const max = Math.max(...data.equityCurve.map((item) => item.equity));
                  const height = max === min ? 32 : 20 + ((point.equity - min) / (max - min)) * 64;
                  return <span key={`${point.timestamp}-${index}`} style={{ height: `${height}px` }} title={money(point.equity)} />;
                })
              ) : (
                <small>Equity curve begins after the first autonomous tick.</small>
              )}
            </div>
            <button
              className="panel-action"
              onClick={() => action("backtest", () => api("/api/backtests/run", { method: "POST" }))}
              disabled={!!busy}
            >
              <CalendarClock size={18} />
              {busy === "backtest" ? "Running Backtest" : "Run Backtest"}
            </button>
          </article>

          <article className="panel lab-panel panel-anchor" id="validation">
            <PanelHeader
              icon={DatabaseZap}
              title="Performance Lab"
              action={currentValidationRun?.status ?? data.liveReadiness?.status ?? "No validation run"}
            />

            <div className="lab-controls">
              <label>
                <span>Start</span>
                <input type="date" value={validationStart} onChange={(event) => setValidationStart(event.target.value)} />
              </label>
              <label>
                <span>End</span>
                <input type="date" value={validationEnd} onChange={(event) => setValidationEnd(event.target.value)} />
              </label>
              <label>
                <span>Balance</span>
                <input
                  type="number"
                  min="100"
                  step="100"
                  value={validationBalance}
                  onChange={(event) => setValidationBalance(event.target.value)}
                />
              </label>
              <label>
                <span>Tick Minutes</span>
                <input
                  type="number"
                  min="1"
                  max="60"
                  step="1"
                  value={validationTickMinutes}
                  onChange={(event) => setValidationTickMinutes(event.target.value)}
                />
              </label>
              <label>
                <span>Max Sessions</span>
                <input
                  type="number"
                  min="1"
                  step="1"
                  placeholder="All"
                  value={validationMaxSessions}
                  onChange={(event) => setValidationMaxSessions(event.target.value)}
                />
              </label>
              <label>
                <span>Full Data Cost</span>
                <input
                  type="number"
                  min="0"
                  step="1"
                  value={validationCost}
                  onChange={(event) => setValidationCost(event.target.value)}
                />
              </label>
            </div>

            <div className="lab-actions">
              <button
                title="Run blind chronological historical validation"
                onClick={() =>
                  action("validation historical", async () => {
                    const result = await api<ValidationRunResult>("/api/validation/historical/run", {
                      method: "POST",
                      body: JSON.stringify(baseValidationRequest("blind_historical", "Blind Historical Validation"))
                    });
                    setLastValidationResult(result);
                    setLastWalkForwardResult(null);
                    setLastComparisonResult(null);
                    return result;
                  })
                }
                disabled={!!busy || !validationStart || !validationEnd}
              >
                <Radar size={18} />
                {busy === "validation historical" ? "Running" : "Blind Run"}
              </button>
              <button
                title="Run final holdout validation"
                onClick={() =>
                  action("validation holdout", async () => {
                    const result = await api<ValidationRunResult>("/api/validation/final-holdout/run", {
                      method: "POST",
                      body: JSON.stringify(baseValidationRequest("final_holdout", "Final Holdout Validation"))
                    });
                    setLastValidationResult(result);
                    setLastWalkForwardResult(null);
                    setLastComparisonResult(null);
                    return result;
                  })
                }
                disabled={!!busy || !validationStart || !validationEnd}
              >
                <CheckCircle2 size={18} />
                {busy === "validation holdout" ? "Running" : "Final Holdout"}
              </button>
              <button
                title="Run rolling walk-forward validation"
                onClick={() =>
                  action("walk forward", async () => {
                    const result = await api<WalkForwardValidationResult>("/api/validation/walk-forward/run", {
                      method: "POST",
                      body: JSON.stringify({
                        start_date: validationStart,
                        end_date: validationEnd,
                        training_months: 3,
                        validation_months: 1,
                        starting_balance: validationStartingBalance,
                        deterministic_seed: 42,
                        tick_minutes: validationTick,
                        max_windows: validationMaxSessionsValue
                      })
                    });
                    setLastWalkForwardResult(result);
                    setLastValidationResult(result.windows.at(-1)?.validation_result ?? null);
                    setLastComparisonResult(null);
                    return result;
                  })
                }
                disabled={!!busy || !validationStart || !validationEnd}
              >
                <CalendarClock size={18} />
                {busy === "walk forward" ? "Running" : "Walk-Forward"}
              </button>
              <button
                title="Compare Basic Data against Full Market historical feed availability"
                onClick={() =>
                  action("basic vs full", async () => {
                    const result = await api<BasicVsFullMarketComparisonResult>("/api/validation/basic-vs-full/run", {
                      method: "POST",
                      body: JSON.stringify({
                        start_date: validationStart,
                        end_date: validationEnd,
                        starting_balance: validationStartingBalance,
                        deterministic_seed: 42,
                        tick_minutes: validationTick,
                        estimated_subscription_cost: Number(validationCost) || 0,
                        max_sessions: validationMaxSessionsValue
                      })
                    });
                    setLastComparisonResult(result);
                    setLastValidationResult(result.full_market_result);
                    setLastWalkForwardResult(null);
                    return result;
                  })
                }
                disabled={!!busy || !validationStart || !validationEnd}
              >
                <DatabaseZap size={18} />
                {busy === "basic vs full" ? "Running" : "Basic vs Full"}
              </button>
              <button
                title="Start formal real-time paper validation with a fresh paper balance"
                onClick={() =>
                  action("paper validation", () =>
                    api("/api/validation/paper/start", {
                      method: "POST",
                      body: JSON.stringify({ starting_balance: validationStartingBalance })
                    })
                  )
                }
                disabled={!!busy}
              >
                <Play size={18} />
                Start Paper Validation
              </button>
            </div>

            <div className="lab-status-row">
              <span className={`pill ${classForValidationStatus(currentValidationRun?.status)}`}>
                {currentValidationRun?.status ?? "NO HISTORICAL VALIDATION"}
              </span>
              <span className={`pill ${data.liveReadiness?.live_gate_still_required ? "danger" : "good"}`}>
                LIVE TRADING LOCKED
              </span>
              <span className={`pill ${currentValidationRun?.anti_cherry_picking_passed ? "good" : "warning"}`}>
                {currentValidationRun?.anti_cherry_picking_passed ? "ANTI-CHERRY PASS" : "OFFICIAL RULES NOT MET"}
              </span>
            </div>

            <div className="lab-grid">
              <div className="validation-block">
                <strong>Current Test</strong>
                <div className="limit-list">
                  <Limit label="Mode" value={titleCase(currentValidationRun?.mode)} />
                  <Limit label="Period" value={currentValidationRun ? `${currentValidationRun.start_date} to ${currentValidationRun.end_date}` : `${validationStart} to ${validationEnd}`} />
                  <Limit label="Partition" value={currentValidationRun?.partition ?? "--"} />
                  <Limit label="Config ID" value={currentValidationRun?.validation_config_id ?? "--"} />
                  <Limit label="Starting balance" value={money(currentValidationMetrics?.starting_balance ?? validationStartingBalance)} />
                  <Limit label="Current balance" value={money(currentValidationRun?.current_balance)} />
                  <Limit label="Simulated clock" value={dateTimeText(currentValidationRun?.simulated_end)} />
                  <Limit label="Market regime" value={titleCase(currentValidationRun?.market_regime)} />
                </div>
              </div>

              <div className="validation-block">
                <strong>Results</strong>
                <div className="limit-list">
                  <Limit label="Net P/L" value={money(currentValidationMetrics?.net_pnl)} />
                  <Limit label="Realized / Unrealized" value={`${money(currentValidationMetrics?.realized_pnl)} / ${money(currentValidationMetrics?.unrealized_pnl)}`} />
                  <Limit label="Return" value={pct(currentValidationMetrics?.return_pct)} />
                  <Limit label="Trades W/L/B" value={`${currentValidationMetrics?.total_trades ?? 0} | ${currentValidationMetrics?.winning_trades ?? 0}/${currentValidationMetrics?.losing_trades ?? 0}/${currentValidationMetrics?.breakeven_trades ?? 0}`} />
                  <Limit label="Win rate" value={pct(currentValidationMetrics?.win_rate)} />
                  <Limit label="Expectancy" value={moneyOrSample(currentValidationMetrics?.expectancy_per_trade)} />
                  <Limit label="Profit factor" value={numberOrSample(currentValidationMetrics?.profit_factor)} />
                  <Limit label="Sharpe / Sortino" value={`${numberOrSample(currentValidationMetrics?.sharpe_ratio)} / ${numberOrSample(currentValidationMetrics?.sortino_ratio)}`} />
                  <Limit label="Max drawdown" value={`${money(currentValidationMetrics?.maximum_drawdown)} / ${pct(currentValidationMetrics?.maximum_drawdown_pct)}`} />
                  <Limit label="Ledger reconciliation" value={currentValidationMetrics?.reconciliation?.reconciled ? "Reconciled" : "Needs official data review"} />
                </div>
              </div>

              <div className="validation-block">
                <strong>Data Quality</strong>
                <div className="limit-list">
                  <Limit label="Real historical data" value={currentValidationRun?.data_quality.real_historical_data ? "Yes" : "No"} />
                  <Limit label="Metrics reconciled" value={currentValidationRun?.data_quality.metrics_reconciled ? "Yes" : "No"} />
                  <Limit label="Reconciliation error" value={money(currentValidationRun?.data_quality.reconciliation_error)} />
                  <Limit label="Future leakage" value={`${currentValidationRun?.data_quality.future_leakage_events ?? 0}`} />
                  <Limit label="Missing bars / quotes" value={`${currentValidationRun?.data_quality.missing_bars ?? 0} / ${currentValidationRun?.data_quality.missing_quotes ?? 0}`} />
                  <Limit label="Missing options" value={`${currentValidationRun?.data_quality.missing_option_chains ?? 0}`} />
                  <Limit label="Stale records" value={`${currentValidationRun?.data_quality.stale_records ?? 0}`} />
                  <Limit label="Unavailable news" value={`${currentValidationRun?.data_quality.unavailable_news ?? 0}`} />
                  <Limit label="Unavailable SEC / macro" value={`${currentValidationRun?.data_quality.unavailable_sec_filings ?? 0} / ${currentValidationRun?.data_quality.unavailable_macro ?? 0}`} />
                  <Limit label="Invalid" value={currentValidationRun?.data_quality.invalid ? "Yes" : "No"} />
                </div>
                <ValidationNotes
                  items={[
                    ...(currentValidationRun?.data_quality.notes ?? []),
                    ...(currentValidationRun?.data_quality.substitutions_modeling ?? [])
                  ]}
                  emptyText="No data-quality warnings recorded."
                />
              </div>

              <div className="validation-block">
                <strong>Outlier Dependency</strong>
                <div className="limit-list">
                  <Limit label="Largest winner dependence" value={pct(currentValidationRun?.outlier_dependency.largest_trade_dependency_pct)} />
                  <Limit label="Without top winner" value={money(currentValidationRun?.outlier_dependency.without_top_1_winner)} />
                  <Limit label="Without top 3" value={money(currentValidationRun?.outlier_dependency.without_top_3_winners)} />
                  <Limit label="Without High-Conviction" value={money(currentValidationRun?.outlier_dependency.without_high_conviction_trades)} />
                  <Limit label="Highly dependent" value={currentValidationRun?.outlier_dependency.highly_dependent ? "Yes" : "No"} />
                  <Limit label="Failed HC candidates" value={`${currentValidationMetrics?.failed_high_conviction_candidates ?? 0}`} />
                </div>
                <ValidationNotes items={currentValidationRun?.outlier_dependency.notes ?? []} emptyText="No outlier dependency notes." />
              </div>
            </div>

            <div className="lab-split">
              <ContributionList
                title="Strategy Contribution"
                items={currentValidationMetrics?.performance_by_strategy ?? {}}
                emptyText="No completed validation trades yet."
              />
              <ContributionList
                title="Regime Breakdown"
                items={currentValidationMetrics?.performance_by_market_regime ?? {}}
                emptyText="No regime P/L measured yet."
              />
              <ContributionList
                title="Score Buckets"
                items={currentValidationMetrics?.performance_by_opportunity_score_bucket ?? {}}
                emptyText="No score buckets measured yet."
              />
            </div>

            {lastWalkForwardResult ? (
              <div className="validation-block full">
                <strong>Walk-Forward Summary</strong>
                <div className="report-grid">
                  <Limit label="Status" value={lastWalkForwardResult.status} />
                  <Limit label="Windows" value={`${lastWalkForwardResult.windows.length}`} />
                  <Limit label="Aggregate P/L" value={money(lastWalkForwardResult.aggregate_validation_metrics.net_pnl)} />
                  <Limit label="Aggregate trades" value={`${lastWalkForwardResult.aggregate_validation_metrics.total_trades}`} />
                </div>
                <ValidationNotes items={lastWalkForwardResult.failure_reasons} emptyText="No walk-forward failures recorded." />
              </div>
            ) : null}

            {lastComparisonResult ? (
              <div className="validation-block full">
                <strong>Basic vs Full Market A/B</strong>
                <div className="report-grid">
                  <Limit label="Conclusion" value={lastComparisonResult.conclusion} />
                  <Limit label="P/L delta" value={money(lastComparisonResult.pnl_delta)} />
                  <Limit label="Trades delta" value={`${lastComparisonResult.trades_executed_delta}`} />
                  <Limit label="Expectancy delta" value={money(lastComparisonResult.expectancy_delta)} />
                  <Limit label="Subscription cost" value={money(lastComparisonResult.estimated_subscription_cost)} />
                  <Limit label="Full net advantage" value={money(lastComparisonResult.full_market_net_advantage)} />
                </div>
              </div>
            ) : null}

            <div className="validation-block full">
              <strong>Live Readiness</strong>
              <div className="decision-box">
                <p>{data.liveReadiness?.message ?? "Live trading remains disabled. No readiness report loaded yet."}</p>
                <small>Status: {data.liveReadiness?.status ?? "--"}</small>
              </div>
              <div className="health-list">
                {data.liveReadiness?.checks.map((check) => (
                  <div className="health-row" key={`readiness-${check.name}`}>
                    {check.ok ? <CheckCircle2 size={17} /> : <XCircle size={17} />}
                    <div>
                      <strong>{check.name.replaceAll("_", " ")}</strong>
                      <span>{check.detail}</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="validation-block full">
              <strong>Validation History</strong>
              <div className="table-list">
                {data.validationRuns.slice(0, 6).map((run) => (
                  <div className="validation-history-row" key={run.run_id}>
                    <span>#{run.run_number}</span>
                    <span>{titleCase(run.mode)}</span>
                    <span>{run.start_date} to {run.end_date}</span>
                    <span className={classForValidationStatus(run.status)}>{run.status}</span>
                    <span className={positiveClass(run.metrics.net_pnl)}>{money(run.metrics.net_pnl)}</span>
                  </div>
                ))}
                {!data.validationRuns.length ? <EmptyState text="Validation runs appear here after Performance Lab tests." /> : null}
              </div>
            </div>

            <ValidationNotes items={currentValidationRun?.failure_reasons ?? []} emptyText="No validation failure reasons recorded." />
          </article>

          <article className="panel panel-anchor journal-panel" id="journal">
            <PanelHeader icon={SquareStack} title="Journal" action={`${data.journal.length} records`} />
            <div className="journal-list">
              {data.journal.slice(0, 12).map((entry) => (
                <div className="journal-row" key={entry.id}>
                  <div>
                    <strong>{entry.ticker}</strong>
                    <span>{entry.setup_type} | {entry.decision}</span>
                  </div>
                  <ScoreDial label="Opp" value={entry.opportunity_score} />
                  <div>
                    <strong className={entry.realized_pnl >= 0 ? "text-good" : "text-danger"}>
                      {money(entry.realized_pnl)}
                    </strong>
                    <span>{entry.high_conviction ? "High-Conviction" : "Normal"}</span>
                  </div>
                  <small>
                    {entry.rejection_reasons[0] ??
                      entry.approval_reasons[0] ??
                      String(entry.management_actions[0]?.reason ?? "Recorded")}
                  </small>
                </div>
              ))}
              {!data.journal.length ? <EmptyState text="Journal entries appear after Nancy considers setups." /> : null}
            </div>
          </article>

          <article className="panel">
            <PanelHeader icon={CheckCircle2} title="System Health" action={`${healthyChecks}/${data.status?.checks.length ?? 0}`} />
            <div className="health-list">
              {data.status?.checks.map((check) => (
                <div className="health-row" key={check.name}>
                  {check.ok ? <CheckCircle2 size={17} /> : <XCircle size={17} />}
                  <div>
                    <strong>{check.name.replaceAll("_", " ")}</strong>
                    <span>{check.detail}</span>
                  </div>
                </div>
              ))}
            </div>
          </article>

          <article className="panel settings-panel panel-anchor" id="settings">
            <PanelHeader icon={SlidersHorizontal} title="Market Data" action={data.status?.market_data.mode === "full_market" ? "Full" : "Basic"} />
            <div className="segmented">
              <button
                className={data.status?.market_data.mode === "basic" ? "active" : ""}
                onClick={() => action("basic data", () => api("/api/market-data/basic", { method: "POST" }))}
                disabled={!!busy}
              >
                Basic
              </button>
              <button
                className={data.status?.market_data.mode === "full_market" ? "active" : ""}
                onClick={() => action("full market", () => api("/api/market-data/activate-full", { method: "POST" }))}
                disabled={!!busy}
              >
                Full Market
              </button>
            </div>
            <div className="capability-list">
              <Capability label="Consolidated equities" active={!!data.status?.market_data.full_consolidated_equities} />
              <Capability label="Real-time options" active={!!data.status?.market_data.real_time_options} />
              <Capability label="Full-market scanner" active={!!data.status?.market_data.full_market_scanner} />
              <Capability label="High-conviction paper" active={!!data.status?.high_conviction_enabled} />
            </div>
          </article>
        </section>

        <footer className="footer-line">
          <span>Last updated {lastUpdated ? lastUpdated.toLocaleTimeString() : "pending"}</span>
          <span>Live trading gate locked unless every safety check passes.</span>
        </footer>
      </section>
    </main>
  );
}

function OpportunityDetail({
  opportunity,
  accountEquity
}: {
  opportunity: Opportunity;
  accountEquity: number;
}) {
  const portfolioImpact = accountEquity > 0 ? opportunity.proposed_position_size / accountEquity : null;
  const decisionReasons = opportunity.approval_status === "approved"
    ? opportunity.approval_reasons
    : opportunity.rejection_reasons;
  return (
    <div className="opportunity-detail" aria-label={`${opportunity.symbol} opportunity detail`}>
      <div className="detail-heading">
        <div>
          <strong>{opportunity.symbol}</strong>
          <span>{titleCase(opportunity.direction)} | {titleCase(opportunity.classification)}</span>
        </div>
        <span className={`status-chip ${opportunity.approval_status}`}>
          {titleCase(opportunity.approval_status)}
        </span>
      </div>

      <div className="mini-chart" aria-label="Chart">
        {[opportunity.trend_score, opportunity.chart_score, opportunity.volume_liquidity_score, opportunity.volatility_score].map((value, index) => (
          <span key={`${opportunity.symbol}-bar-${index}`} style={{ height: `${24 + value * 0.58}px` }} title={`${value}`} />
        ))}
      </div>

      <div className="detail-grid">
        <Limit label="Current price" value={money(opportunity.quote.last)} />
        <Limit label="Bid / Ask" value={`${money(opportunity.quote.bid)} / ${money(opportunity.quote.ask)}`} />
        <Limit label="Spread" value={`${money(opportunity.spread)} (${(opportunity.quote.last ? (opportunity.spread / opportunity.quote.last) * 100 : 0).toFixed(2)}%)`} />
        <Limit label="Volume / Rel Vol" value={`${compact(opportunity.quote.volume)} / ${opportunity.quote.avg_volume ? (opportunity.quote.volume / opportunity.quote.avg_volume).toFixed(1) : "0.0"}x`} />
        <Limit label="Trend" value={`${opportunity.trend_score} | ${titleCase(opportunity.trend_regime)}`} />
        <Limit label="Support / Resistance" value={`${opportunity.support ? money(opportunity.support) : "--"} / ${opportunity.resistance ? money(opportunity.resistance) : "--"}`} />
        <Limit label="VWAP" value={opportunity.vwap ? money(opportunity.vwap) : "--"} />
        <Limit label="Composite / Confidence" value={`${opportunity.composite_opportunity_score} / ${opportunity.confidence}`} />
        <Limit label="Entry / Stop" value={`${money(opportunity.proposed_entry)} / ${opportunity.stop ? money(opportunity.stop) : "--"}`} />
        <Limit label="Target / R:R" value={`${opportunity.targets[0] ? money(opportunity.targets[0]) : "--"} / ${opportunity.reward_risk.toFixed(2)}`} />
        <Limit label="Position / Risk" value={`${money(opportunity.proposed_position_size)} / ${money(opportunity.risk_amount)}`} />
        <Limit label="Portfolio impact" value={portfolioImpact === null ? "--" : `${(portfolioImpact * 100).toFixed(1)}%`} />
        <Limit label="Data age" value={`${ageText(opportunity.data_freshness.age_seconds)} / ${opportunity.data_freshness.stale ? "STALE" : "FRESH"}`} />
        <Limit label="Expected slippage" value={money(opportunity.expected_slippage)} />
        <Limit label="1m / 5m / 15m" value={`${opportunity.trend_score_1m} / ${opportunity.trend_score_5m} / ${opportunity.trend_score_15m}`} />
        <Limit label="1h / D / W" value={`${opportunity.trend_score_1h} / ${opportunity.trend_score_daily} / ${opportunity.trend_score_weekly}`} />
        <Limit label="RS / Options" value={`${opportunity.relative_strength_score} / ${opportunity.options_score}`} />
        <Limit label="Risk score" value={`${opportunity.risk_score}`} />
      </div>

      <div className="decision-box">
        <strong>Score breakdown</strong>
        <p>{opportunity.opportunity_score_breakdown.explanation}</p>
        <small>
          Families: {Object.entries(opportunity.opportunity_score_breakdown.family_contributions)
            .map(([family, value]) => `${titleCase(family)} ${value.toFixed(1)}`)
            .join(" | ") || "None"}
        </small>
      </div>

      <div className="chip-section">
        <strong>Detected setups</strong>
        <div className="chip-list">
          {opportunity.detected_strategies.map((strategy) => <span key={strategy}>{titleCase(strategy)}</span>)}
        </div>
      </div>
      <div className="chip-section">
        <strong>Confirmations</strong>
        <div className="chip-list">
          {opportunity.confirming_signals.map((signal) => <span key={`${signal.strategy}-${signal.family}`}>{titleCase(signal.family)}</span>)}
          {!opportunity.confirming_signals.length ? <span>None</span> : null}
        </div>
      </div>
      <div className="chip-section">
        <strong>Conflicts</strong>
        <div className="chip-list warning-chips">
          {opportunity.conflicting_signals.map((signal) => <span key={`${signal.strategy}-${signal.family}`}>{titleCase(signal.strategy)}</span>)}
          {!opportunity.conflicting_signals.length ? <span>None</span> : null}
        </div>
      </div>
      <div className="decision-box">
        <strong>Nancy decision</strong>
        <p>{decisionReasons[0] ?? opportunity.thesis}</p>
        <small>
          Codes: {[...opportunity.rejection_reason_codes, ...opportunity.approval_reason_codes].join(", ") || "WATCHING"}
        </small>
        <small>{opportunity.lifecycle.join(" -> ")}</small>
      </div>
    </div>
  );
}

function Metric({
  icon: Icon,
  label,
  value,
  note,
  status
}: {
  icon: LucideIcon;
  label: string;
  value: string;
  note: string;
  status?: string;
}) {
  return (
    <article className="metric-card">
      <Icon size={20} />
      <div>
        <span>{label}</span>
        <strong className={status}>{value}</strong>
        <small>{note}</small>
      </div>
    </article>
  );
}

function PanelHeader({
  icon: Icon,
  title,
  action
}: {
  icon: LucideIcon;
  title: string;
  action: string;
}) {
  return (
    <div className="panel-header">
      <div>
        <Icon size={18} />
        <h2>{title}</h2>
      </div>
      <span>{action}</span>
    </div>
  );
}

function ScoreDial({ label, value }: { label: string; value: number }) {
  return (
    <div className={`score-dial ${classForRisk(100 - value)}`}>
      <strong>{value}</strong>
      <span>{label}</span>
    </div>
  );
}

function Limit({ label, value }: { label: string; value: string }) {
  return (
    <div className="limit-row">
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

function ValidationNotes({ items, emptyText }: { items: string[]; emptyText: string }) {
  if (!items.length) {
    return <EmptyState text={emptyText} />;
  }
  return (
    <div className="blockers validation-notes">
      {items.slice(0, 8).map((item) => (
        <span key={item}>{item}</span>
      ))}
    </div>
  );
}

function ContributionList({
  title,
  items,
  emptyText
}: {
  title: string;
  items: Record<string, number>;
  emptyText: string;
}) {
  const rows = Object.entries(items).sort(([, left], [, right]) => Math.abs(right) - Math.abs(left));
  return (
    <div className="validation-block">
      <strong>{title}</strong>
      <div className="table-list">
        {rows.slice(0, 6).map(([label, value]) => (
          <div className="table-row" key={`${title}-${label}`}>
            <span>{titleCase(label)}</span>
            <span className={positiveClass(value)}>{money(value)}</span>
          </div>
        ))}
        {!rows.length ? <EmptyState text={emptyText} /> : null}
      </div>
    </div>
  );
}

function Capability({ label, active }: { label: string; active: boolean }) {
  return (
    <div className="capability">
      {active ? <CheckCircle2 size={17} /> : <XCircle size={17} />}
      <span>{label}</span>
    </div>
  );
}

function EmptyState({ text }: { text: string }) {
  return <div className="empty-state">{text}</div>;
}
