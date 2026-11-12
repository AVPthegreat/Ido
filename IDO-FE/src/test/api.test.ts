import { describe, expect, it, vi, afterEach } from "vitest";
import { api, ApiError, setToken } from "../api";
import { headline } from "../pages/Benchmark";
import { href, timeAgo } from "../lib";
import { mockFetch } from "./fixtures";

afterEach(() => vi.unstubAllGlobals());

describe("api client", () => {
  it("sends the bearer key and parses JSON", async () => {
    const m = mockFetch(() => ({ body: { login: "meera" } }));
    vi.stubGlobal("fetch", m.fn);
    setToken("ido_abcdefghij_secret");
    const me = await api.me();
    expect(me.login).toBe("meera");
    expect(m.calls[0].url.pathname).toBe("/api/v1/me");
    expect((m.calls[0].init.headers as Record<string, string>).Authorization).toBe("Bearer ido_abcdefghij_secret");
  });

  it("turns the spec error format into ApiError", async () => {
    vi.stubGlobal(
      "fetch",
      mockFetch(() => ({
        status: 409,
        body: { error: { code: "INVALID_TRANSITION", message: "already dismissed", requestId: "req_9" } },
      })).fn,
    );
    const err = await api.resolve(1, "DISMISSED", "why").catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 409, code: "INVALID_TRANSITION", requestId: "req_9" });
    expect(err.message).toBe("already dismissed");
  });

  it("reports network failures plainly", async () => {
    vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")));
    const err = await api.summary().catch((e) => e);
    expect(err).toMatchObject({ status: 0, code: "NETWORK_ERROR" });
  });

  it("drops empty query params and posts JSON bodies", async () => {
    const m = mockFetch(() => ({ body: { finding: {}, resolution: {} } }));
    vi.stubGlobal("fetch", m.fn);
    await api.pullRequests({ repositoryId: undefined, q: "", page: 2 });
    expect(m.calls[0].url.search).toBe("?page=2");
    await api.resolve(5, "FALSE_POSITIVE", "test data");
    expect(m.calls[1].init.method).toBe("POST");
    expect(JSON.parse(String(m.calls[1].init.body))).toEqual({ resolution: "FALSE_POSITIVE", reason: "test data" });
  });
});

describe("helpers", () => {
  it("formats relative time", () => {
    const now = Date.parse("2026-11-12T12:00:00Z");
    expect(timeAgo("2026-11-12T11:57:00Z", now)).toBe("3 min ago");
    expect(timeAgo(null, now)).toBe("never");
    expect(timeAgo("2026-11-10T12:00:00Z", now)).toBe("2 d ago");
  });

  it("builds hash links", () => {
    expect(href("/pulls", { repo: 3, q: "" })).toBe("#/pulls?repo=3");
  });

  it("derives F1 only from real precision and recall", () => {
    expect(headline({ precision: 0.8, recall_localized: 0.6 }).f1).toBeCloseTo(0.6857, 3);
    expect(headline({ precision: 0.8 }).f1).toBeNull();
    expect(headline({ f1: 0.5, precision: 1, recall_localized: 1 }).f1).toBe(0.5);
  });
});
