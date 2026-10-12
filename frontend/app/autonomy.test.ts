import { describe, expect, it } from "vitest";
import { schedulePayload, type TradingSchedule } from "./autonomy";

const schedule: TradingSchedule = { enabled: true, start_time: "09:30:00", end_time: "16:00:00", close_buffer_minutes: 5, analysis_extended_hours: true, timezone: "America/New_York" };

describe("paper schedule", () => {
  it("sends the canonical exchange timezone and explicit authorization", () => {
    expect(schedulePayload(schedule)).toEqual({ ...schedule, start_time: "09:30", end_time: "16:00" });
    expect(schedulePayload({ ...schedule, enabled: false }).enabled).toBe(false);
  });
  it("rejects a backwards session window", () => {
    expect(() => schedulePayload({ ...schedule, start_time: "17:00" })).toThrow();
  });
});
