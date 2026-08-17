import { describe, expect, it } from "vitest";

import { classForValidationStatus, parsePositiveIntegerOrNull } from "./validationLab";

describe("validation lab helpers", () => {
  it("maps validation statuses to non-live UI tones", () => {
    expect(classForValidationStatus("FAILED")).toBe("danger");
    expect(classForValidationStatus("INVALID DATA QUALITY")).toBe("danger");
    expect(classForValidationStatus("INSUFFICIENT DATA")).toBe("warning");
    expect(classForValidationStatus("RESEARCH REPLAY - NOT OFFICIAL VALIDATION")).toBe("warning");
    expect(classForValidationStatus("PAPER VALIDATION REQUIRED")).toBe("good");
    expect(classForValidationStatus(undefined)).toBe("data");
  });

  it("treats blank or invalid session caps as uncapped", () => {
    expect(parsePositiveIntegerOrNull("")).toBeNull();
    expect(parsePositiveIntegerOrNull("0")).toBeNull();
    expect(parsePositiveIntegerOrNull("2.8")).toBe(2);
    expect(parsePositiveIntegerOrNull("12")).toBe(12);
  });
});
