import { describe, expect, it } from "vitest";
import { pickEntry } from "../entry";

describe("pickEntry", () => {
  it("shows the landing page at the root", () => {
    expect(pickEntry("/", "")).toEqual({ page: "landing" });
    expect(pickEntry("/", "#")).toEqual({ page: "landing" });
  });
  it("shows the dashboard at /dashboard", () => {
    expect(pickEntry("/dashboard", "")).toEqual({ page: "dashboard" });
    expect(pickEntry("/dashboard/", "#/pulls/3")).toEqual({ page: "dashboard" });
    expect(pickEntry("/dashboard/anything", "")).toEqual({ page: "dashboard" });
  });
  it("sends old dashboard links on to /dashboard", () => {
    expect(pickEntry("/", "#/pulls/7")).toEqual({ page: "dashboard", redirect: "/dashboard#/pulls/7" });
  });
  it("sends the public pages' short addresses on to the pages", () => {
    expect(pickEntry("/benchmark", "")).toEqual({ page: "dashboard", redirect: "/dashboard#/benchmark" });
    expect(pickEntry("/how-it-works/", "")).toEqual({ page: "dashboard", redirect: "/dashboard#/how-it-works" });
    expect(pickEntry("/concepts/verification-gate", "")).toEqual({ page: "dashboard", redirect: "/dashboard#/concepts/verification-gate" });
    expect(pickEntry("/benchmarks", "")).toEqual({ page: "landing" });
  });
  it("does not treat look-alike paths as the dashboard", () => {
    expect(pickEntry("/dashboardx", "")).toEqual({ page: "landing" });
  });
});
