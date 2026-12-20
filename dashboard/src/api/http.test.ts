import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  apiGet,
  apiPost,
  buildApiUrl,
  setUnauthorizedHandler
} from "./http";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" }
  });
}

describe("api http client", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    setUnauthorizedHandler(null);
  });

  it("builds URLs with encoded query values and skips empty values", () => {
    expect(
      buildApiUrl("/proxy/list", {
        pool: "elite",
        q: "a b",
        empty: "",
        nothing: undefined,
        zero: 0
      })
    ).toBe("/api/proxy/list?pool=elite&q=a+b&zero=0");
  });

  it("sends JSON requests with credentials and parses responses", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ ok: true }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await apiPost<{ ok: boolean }>("/sources", { name: "demo" });

    expect(result).toEqual({ ok: true });
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/sources");
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("include");
    expect(init.body).toBe(JSON.stringify({ name: "demo" }));
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("application/json");
  });

  it("turns error responses into ApiError with backend detail", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "invalid rule" }, 422)));

    await expect(apiGet("/rules/bad")).rejects.toMatchObject({
      name: "ApiError",
      status: 422,
      detail: "invalid rule"
    });
  });

  it("formats validation error arrays", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ detail: [{ msg: "bad field" }, { msg: "second" }] }, 422))
    );

    await expect(apiGet("/rules/bad")).rejects.toMatchObject({
      status: 422,
      detail: "bad field; second"
    });
  });

  it("notifies the unauthorized handler on 401 unless skipped", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    vi.stubGlobal("fetch", vi.fn().mockImplementation(() => Promise.resolve(jsonResponse({ detail: "auth" }, 401))));

    await expect(apiGet("/stats")).rejects.toBeInstanceOf(ApiError);
    expect(handler).toHaveBeenCalledTimes(1);

    await expect(apiGet("/auth/session", { skipUnauthorizedHandler: true })).rejects.toMatchObject({
      status: 401
    });
    expect(handler).toHaveBeenCalledTimes(1);
  });

  it("times out hanging requests", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(
        (_url: string, init: RequestInit) =>
          new Promise((_resolve, reject) => {
            init.signal?.addEventListener("abort", () => {
              reject(new DOMException("aborted", "AbortError"));
            });
          })
      )
    );

    await expect(apiGet("/stats", { timeoutMs: 20 })).rejects.toMatchObject({
      code: "timeout",
      status: 0
    });
  });

  it("reports network failures distinctly", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("failed to fetch")));

    await expect(apiGet("/stats")).rejects.toMatchObject({
      code: "network",
      status: 0
    });
  });
});
