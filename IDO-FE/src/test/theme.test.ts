import { describe, expect, it } from "vitest";
import { pickTheme } from "../theme";

describe("pickTheme", () => {
  it("defaults to glass", () => expect(pickTheme("", null)).toBe("glass"));
  it("takes the query parameter first", () => expect(pickTheme("?theme=clay", "glass")).toBe("clay"));
  it("falls back to the stored choice", () => expect(pickTheme("", "clay")).toBe("clay"));
  it("ignores unknown values", () => expect(pickTheme("?theme=neon", "bogus")).toBe("glass"));
});
