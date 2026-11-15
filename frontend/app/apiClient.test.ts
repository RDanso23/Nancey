import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, ConnectionChangedError, setOperatorToken } from "./apiClient";

afterEach(() => {
  setOperatorToken(null);
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("operator connection", () => {
  it("uses the dashboard origin and only sends the entered memory token", async () => {
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "");
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    setOperatorToken(" operator-secret ");
    await api("/api/status");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/status");
    expect(fetchMock.mock.calls[0][1].headers.get("Authorization")).toBe("Bearer operator-secret");
    setOperatorToken(null);
    fetchMock.mockResolvedValue(Response.json({ ok: true }));
    await api("/api/status");
    expect(fetchMock.mock.calls[1][1].headers.has("Authorization")).toBe(false);
  });

  it("reports authentication and validation errors usefully", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ detail: "Unauthorized" }, { status: 401 })));
    await expect(api("/api/status")).rejects.toMatchObject({ status: 401, message: expect.stringContaining("operator API token") });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ detail: [{ loc: ["body", "start_date"], msg: "Invalid date" }] }, { status: 422 })));
    await expect(api("/api/replay/start")).rejects.toEqual(new ApiError(422, "start_date: Invalid date"));
  });

  it("discards an outstanding response after disconnect instead of restoring private data", async () => {
    let resolve: (response: Response) => void = () => undefined;
    vi.stubGlobal("fetch", vi.fn().mockReturnValue(new Promise<Response>((done) => { resolve = done; })));
    setOperatorToken("secret");
    const pending = api("/api/account");
    setOperatorToken(null);
    resolve(Response.json({ equity: 2000 }));
    await expect(pending).rejects.toBeInstanceOf(ConnectionChangedError);
  });
});
