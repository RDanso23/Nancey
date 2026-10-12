export type TradingSchedule = {
  enabled: boolean;
  start_time: string;
  end_time: string;
  close_buffer_minutes: number;
  analysis_extended_hours: boolean;
  timezone: "America/New_York";
};

export type AutonomyStatus = {
  mode: "paper_auto";
  data_source: "alpaca" | "demo";
  broker: "local" | "alpaca";
  schedule: TradingSchedule;
  state: string;
  health: string;
  last_error: string | null;
  halt_latched: boolean;
  risk_profile: string;
  risk_limits: { risk_per_trade: number; daily_loss: number };
  disabled_strategies: Record<string, unknown>;
  live_manual_available: false;
  live_auto_available: false;
};

export function schedulePayload(schedule: TradingSchedule): TradingSchedule {
  const start = schedule.start_time.slice(0, 5);
  const end = schedule.end_time.slice(0, 5);
  if (!/^\d{2}:\d{2}$/.test(start) || !/^\d{2}:\d{2}$/.test(end) || start >= end) {
    throw new Error("Select a start time before the end time.");
  }
  return { ...schedule, start_time: start, end_time: end, timezone: "America/New_York" };
}
