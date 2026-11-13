import { describe, expect, it } from "vitest";
import { pickPalette, pickTheme } from "../theme";

describe("pickTheme", () => {
  it("defaults to glass", () => expect(pickTheme("", null)).toBe("glass"));
  it("takes the query parameter first", () => expect(pickTheme("?theme=clay", "glass")).toBe("clay"));
  it("falls back to the stored choice", () => expect(pickTheme("", "clay")).toBe("clay"));
  it("ignores unknown values", () => expect(pickTheme("?theme=neon", "bogus")).toBe("glass"));
});

describe("pickPalette", () => {
  it("defaults to aurora", () => expect(pickPalette("", null)).toBe("aurora"));
  it("takes the query parameter", () => expect(pickPalette("?theme=glass&palette=ice", "ocean")).toBe("ice"));
  it("ignores unknown values", () => expect(pickPalette("?palette=neon", null)).toBe("aurora"));
});
