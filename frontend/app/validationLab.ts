export type ValidationStatusTone = "data" | "danger" | "warning" | "good";

export function classForValidationStatus(status: string | undefined): ValidationStatusTone {
  if (!status) return "data";
  if (status.includes("FAILED") || status.includes("INVALID")) return "danger";
  if (status.includes("INSUFFICIENT") || status.includes("RESEARCH")) return "warning";
  if (status.includes("READY") || status.includes("REQUIRED") || status.includes("PROMISING")) {
    return "good";
  }
  return "data";
}

export function parsePositiveIntegerOrNull(value: string): number | null {
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed <= 0) return null;
  return Math.floor(parsed);
}
