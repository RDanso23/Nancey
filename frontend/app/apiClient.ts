let operatorToken: string | null = null;
let connectionVersion = 0;

export class ConnectionChangedError extends Error {}

// Deliberately memory-only: never persist operator credentials in browser storage.
export function setOperatorToken(token: string | null) {
  operatorToken = token?.trim() || null;
  connectionVersion += 1;
}

export class ApiError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message);
    this.name = "ApiError";
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const version = connectionVersion;
  const base = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "").replace(/\/$/, "");
  const headers = new Headers(init?.headers);
  if (init?.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (operatorToken) headers.set("Authorization", `Bearer ${operatorToken}`);
  const response = await fetch(`${base}${path}`, { ...init, headers, cache: "no-store" });
  if (version !== connectionVersion) throw new ConnectionChangedError();
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const payload: { detail?: unknown } = await response.json();
      if (typeof payload.detail === "string") message = payload.detail;
      else if (Array.isArray(payload.detail)) {
        message = payload.detail.map((item: { loc?: string[]; msg?: string }) =>
          `${item.loc?.filter((part) => part !== "body").join(".") || "Request"}: ${item.msg ?? "invalid value"}`
        ).join("; ");
      }
    } catch { /* Keep the HTTP status when the upstream returns a non-JSON error. */ }
    if (version !== connectionVersion) throw new ConnectionChangedError();
    if (response.status === 401) message = "Connect with your operator API token to use Nancy.";
    throw new ApiError(response.status, message);
  }
  const result = await response.json() as T;
  if (version !== connectionVersion) throw new ConnectionChangedError();
  return result;
}
