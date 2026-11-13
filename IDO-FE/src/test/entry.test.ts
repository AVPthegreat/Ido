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
  it("does not treat look-alike paths as the dashboard", () => {
    expect(pickEntry("/dashboardx", "")).toEqual({ page: "landing" });
  });
});
