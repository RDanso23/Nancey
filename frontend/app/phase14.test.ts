import { describe, expect, it } from "vitest";
import { phase14Base, researchProfit, researchSymbols, ResearchStatus } from "./phase14";

describe("research contracts and honest result display", () => {
  it("accepts an explicit fixed universe, rejects duplicate/unsafe selections", () => {
    expect(researchSymbols("spy, QQQ")).toEqual(["SPY", "QQQ"]);
    expect(() => researchSymbols("SPY,SPY")).toThrow();
    expect(() => researchSymbols("../../SPY")).toThrow();
    expect(() => researchSymbols("")).toThrow();
  });
  it("never displays diagnostic/incomplete numbers as financial P/L", () => {
    const status = { state: "INCOMPLETE", net_pnl: 500, financial_run_completed: false } as ResearchStatus;
    expect(researchProfit(status)).toBeNull();
    expect(researchProfit({ ...status, state: "COMPLETED" })).toBeNull();
    expect(researchProfit({ ...status, state: "COMPLETED", net_pnl: 0, financial_run_completed: true })).toBe(0);
  });
  it("direct localhost controls avoid trusting forwarded proxy identities", () => {
    expect(phase14Base("", "localhost")).toBe("http://127.0.0.1:8000");
    expect(phase14Base("", "192.168.1.10")).toBe("");
    expect(phase14Base("https://private.example", "localhost")).toBe("https://private.example");
  });
});
