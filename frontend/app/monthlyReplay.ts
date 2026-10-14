export type MonthlyRequest = { month: string; starting_balance: number; speed: "1x" | "5x" | "20x" | "Instant"; scenario: "baseline" | "adverse" | "favorable" | "all"; validation_category?: "HISTORICAL_AS_OF" | "RETROSPECTIVE"; session_date?: string | null };
export type HistoricalExecutionEvidence = {
  format: "historical-evidence-coverage-v1"; fidelity: string; execution_verified: boolean;
  official_validation: string; source_manifest_sha256: string;
  capabilities: { capability: string; status: string; required: boolean | "CONDITIONAL"; note: string; source_candidates?: string[] }[];
  unverified_quality_assertions: string[];
  sources: Record<string, { url: string; supports: string; does_not_prove: string }>;
  research_backtest: { separate_mode_required: boolean; execution_verified: boolean; official_validation: string; note: string };
};
export type MonthlyScenario = {
  state: string; ending_balance: number | null; net_pnl: number | null;
  account?: { equity: number; day_pnl: number; current_drawdown: number; buying_power: number };
  positions?: { symbol: string; qty: number; entry_price: number; current_price: number; last_action: string; stop_price: number; target_price: number }[];
  orders?: { symbol: string; side: string; qty: number; status: string; filled_qty: number; filled_avg_price: number | null }[];
  opportunities?: { symbol: string; opportunity_score: number; confidence: number; high_conviction_eligible: boolean; approval_status: string; opportunity_score_breakdown: unknown; reasons: string[] }[];
  curve: { timestamp: string; date: string; equity: number }[];
  chart?: { timestamp: string; close: number }[]; chart_symbol?: string;
  trades_used?: number; nancy_state?: string;
  simulated_clock?: string; session_index?: number;
  risk?: { score: number; level: string; daily_loss_remaining: number; portfolio_exposure: number };
  metrics?: { total_trades: number; winning_trades: number; losing_trades: number; win_rate: number | null; profit_factor: number | null; expectancy: number | null; fees: number; slippage: number; sample_warning: string; reconciliation: { reconciled: boolean } } | null;
};
export type MonthlyStatus = {
  id?: string; mode: string; state: string; blockers: string[]; scenario?: string;
  request?: MonthlyRequest; sessions?: { date: string }[]; session_index?: number; simulated_clock?: string;
  freeze?: { git_sha: string; settings_hash: string; evidence_hash: string; risk_profile: string; execution_evidence?: HistoricalExecutionEvidence };
  scenarios: Record<string, MonthlyScenario>; broker_orders_transmitted?: number; official_validation?: string;
};
export function monthlyPayload(month: string, balance: string, speed: MonthlyRequest["speed"], scenario: MonthlyRequest["scenario"], category?: MonthlyRequest["validation_category"]): MonthlyRequest {
  const value = Number(balance);
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(month)) throw new Error("Choose a historical month");
  if (!Number.isFinite(value) || value < 100 || value > 1000000) throw new Error("Starting balance must be $100 to $1,000,000");
  if (category && !["HISTORICAL_AS_OF", "RETROSPECTIVE"].includes(category)) throw new Error("Invalid validation category");
  return { month, starting_balance: value, speed, scenario, ...(category ? { validation_category: category } : {}) };
}
export function historicalMoney(value: number | null | undefined): string {
  return value == null ? "Unavailable" : value.toLocaleString("en-US", { style: "currency", currency: "USD" });
}
