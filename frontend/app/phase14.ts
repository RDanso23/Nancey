export type ResearchStatus = {
  mode: "RETROSPECTIVE_RESEARCH_BACKTEST"; state: string; warning: string;
  official_validation: "INVALID"; financial_run_completed?: boolean;
  diagnostic_complete?: boolean; starting_balance?: number; ending_balance?: number | null;
  net_pnl: number | null; simulated_clock?: string; blockers: string[];
  diagnostics?: { attempted: number; evaluated: number; blocked: number; approximated: number; raw_strategy_detections: number; composites: number; input_failure_counts: Record<string, number> };
  freeze?: { research_feed: string; production_feed: string; production_feed_parity: boolean; coverage: { date: string; symbol: string }[] };
  last_decisions?: { symbol: string; score: number; confidence: number; decision: string; reasons: string[] }[];
};
export type ReplayComparison = { state: string; tested: number; matched: number; diverged: number; unsupported: number; match_rate: number | null; first_divergence: { path?: string; likely_cause: string } | null };
export type ForwardStatus = { state: string; mode: string; session_id?: string | null; feed?: string; data_source?: string; event_count: number; queue_depth?: number; last_received_at?: string; storage_bytes?: number; capture_max_ms?: number; warnings: string[]; coverage?: Record<string, "VERIFIED" | "PARTIAL" | "MISSING" | "NOT_APPLICABLE">; last_replay?: ReplayComparison | null };
export function researchSymbols(value: string): string[] {
  const symbols = value.split(",").map(s => s.trim().toUpperCase()).filter(Boolean);
  if (!symbols.length || symbols.length > 30 || new Set(symbols).size !== symbols.length || symbols.some(s => !/^[A-Z][A-Z0-9.\-]{0,14}$/.test(s))) throw new Error("Enter 1-30 unique historical symbols");
  return symbols;
}
export function researchProfit(status: ResearchStatus | null): number | null {
  return status?.state === "COMPLETED" && status.financial_run_completed ? status.net_pnl : null;
}
export function phase14Base(configured: string, hostname: string): string {
  return !configured && ["localhost", "127.0.0.1", "::1"].includes(hostname) ? "http://127.0.0.1:8000" : configured;
}
