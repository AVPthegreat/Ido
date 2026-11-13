import { afterEach, describe, expect, it } from "vitest";
import { applyPalette, currentPalette, DEFAULT_PALETTE, pickPalette, setPalette, STORAGE_KEY } from "../palette";

afterEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute("data-palette");
  window.history.replaceState(null, "", "/");
});

describe("pickPalette", () => {
  it("defaults to ocean", () => {
    expect(DEFAULT_PALETTE).toBe("ocean");
    expect(pickPalette("", null)).toBe("ocean");
  });
  it("takes the URL parameter before the saved choice", () => expect(pickPalette("?palette=ice", "sunset")).toBe("ice"));
  it("falls back to the saved choice", () => expect(pickPalette("", "sunset")).toBe("sunset"));
  it("ignores unknown values in the URL and in storage", () => {
    expect(pickPalette("?palette=neon", "bogus")).toBe("ocean");
    expect(pickPalette("?palette=neon", "ice")).toBe("ice");
    expect(pickPalette("?palette=", null)).toBe("ocean");
  });
});

describe("applyPalette and setPalette", () => {
  it("paints the saved palette on <html>", () => {
    localStorage.setItem(STORAGE_KEY, "sunset");
    expect(applyPalette()).toBe("sunset");
    expect(document.documentElement.dataset.palette).toBe("sunset");
    expect(currentPalette()).toBe("sunset");
  });
  it("the default needs no attribute", () => {
    expect(applyPalette()).toBe("ocean");
    expect(document.documentElement.hasAttribute("data-palette")).toBe(false);
  });
  it("a URL palette is remembered", () => {
    window.history.replaceState(null, "", "/?palette=ice");
    applyPalette();
    expect(localStorage.getItem(STORAGE_KEY)).toBe("ice");
  });
  it("setPalette saves, paints and puts ?palette= in the address, keeping the hash", () => {
    window.history.replaceState(null, "", "/dashboard#/benchmark");
    setPalette("ice");
    expect(localStorage.getItem(STORAGE_KEY)).toBe("ice");
    expect(document.documentElement.dataset.palette).toBe("ice");
    expect(window.location.search).toBe("?palette=ice");
    expect(window.location.hash).toBe("#/benchmark");
    setPalette("ocean");
    expect(document.documentElement.hasAttribute("data-palette")).toBe(false);
  });
  it("keeps working when storage throws", () => {
    const orig = Storage.prototype.getItem;
    Storage.prototype.getItem = () => {
      throw new Error("blocked");
    };
    try {
      expect(applyPalette()).toBe("ocean");
    } finally {
      Storage.prototype.getItem = orig;
    }
  });
});
