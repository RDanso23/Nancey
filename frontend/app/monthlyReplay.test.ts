import { describe, expect, it } from "vitest";
import { historicalMoney, monthlyPayload } from "./monthlyReplay";

describe("Monthly historical controls", () => {
  it("keeps an unavailable month result distinct from zero profit", () => {
    expect(historicalMoney(null)).toBe("Unavailable");
    expect(historicalMoney(0)).toBe("$0.00");
  });
  it("builds the isolated frozen monthly request", () => {
    expect(monthlyPayload("2026-09", "2000", "Instant", "all")).toEqual({ month: "2026-09", starting_balance: 2000, speed: "Instant", scenario: "all" });
  });
  it("rejects invalid capital and months before sending commands", () => {
    for (const value of ["NaN", "Infinity", "-1", "0", "1000001"]) expect(() => monthlyPayload("2026-09", value, "5x", "adverse")).toThrow();
    expect(() => monthlyPayload("2026-13", "2000", "20x", "baseline")).toThrow();
  });
  it("labels retrospective separately without changing capital or execution settings", () => {
    expect(monthlyPayload("2026-09", "2000", "Instant", "all", "RETROSPECTIVE")).toEqual({ month: "2026-09", starting_balance: 2000, speed: "Instant", scenario: "all", validation_category: "RETROSPECTIVE" });
    expect(monthlyPayload("2026-09", "2000", "Instant", "all", "HISTORICAL_AS_OF").validation_category).toBe("HISTORICAL_AS_OF");
  });
});
