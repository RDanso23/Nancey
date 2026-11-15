import { afterEach, describe, expect, it, vi } from "vitest";
import { proxyApiRequest } from "./apiProxy";

afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); });

describe("same-origin API proxy", () => {
  it("uses runtime backend configuration and forwards caller authentication and JSON", async () => {
    vi.stubEnv("API_BASE_URL", "http://backend:8000");
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ detail: "Invalid date" }, { status: 422 }));
    vi.stubGlobal("fetch", fetchMock);
    const response = await proxyApiRequest(new Request("https://nancy.example/api/replay/start?mode=paper", {
      method: "POST", headers: { Authorization: "Bearer operator-secret", "Content-Type": "application/json" }, body: '{"date":"invalid"}'
    }), ["replay", "start"]);
    expect(String(fetchMock.mock.calls[0][0])).toBe("http://backend:8000/api/replay/start?mode=paper");
    expect(fetchMock.mock.calls[0][1].headers.get("Authorization")).toBe("Bearer operator-secret");
    expect(new TextDecoder().decode(fetchMock.mock.calls[0][1].body)).toBe('{"date":"invalid"}');
    expect(response.status).toBe(422);
    expect(await response.json()).toEqual({ detail: "Invalid date" });
    expect(response.headers.get("Cache-Control")).toBe("no-store");
  });

  it("never supplies a server operator token to an unauthenticated visitor", async () => {
    vi.stubEnv("NANCY_API_TOKEN", "server-secret");
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ detail: "Unauthorized" }, { status: 401, headers: { "WWW-Authenticate": "Bearer" } }));
    vi.stubGlobal("fetch", fetchMock);
    const response = await proxyApiRequest(new Request("https://nancy.example/api/status"), ["status"]);
    expect(fetchMock.mock.calls[0][1].headers.has("Authorization")).toBe(false);
    expect(response.status).toBe(401);
    expect(response.headers.get("WWW-Authenticate")).toBe("Bearer");
  });

  it("rejects path traversal and returns an actionable error for an unreachable backend", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new Error("connection refused"));
    vi.stubGlobal("fetch", fetchMock);
    expect((await proxyApiRequest(new Request("https://nancy.example/api/status"), ["..", "admin"])).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    const response = await proxyApiRequest(new Request("https://nancy.example/api/status"), ["status"]);
    expect(response.status).toBe(502);
    expect((await response.json()).detail).toContain("backend is running");
  });
});
