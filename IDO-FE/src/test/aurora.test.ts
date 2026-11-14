import { createElement } from "react";
import { render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { blobAt, canvasSize, FALLOFF, FIELDS, PATHS, startAurora } from "../aurora";
import { Backdrop } from "../components/Backdrop";
import { PALETTES } from "../palette";

describe("the aurora field", () => {
  it("defines one colour per path for every palette", () => {
    for (const p of PALETTES) {
      const f = FIELDS[p.id];
      expect(f.blobs).toHaveLength(PATHS.length);
      for (const [rgb, a] of f.blobs) {
        expect(rgb.every((v) => v >= 0 && v <= 255)).toBe(true);
        expect(a).toBeGreaterThan(0);
        expect(a).toBeLessThanOrEqual(1);
      }
      expect(f.dim).toBeGreaterThan(0);
      expect(f.dim).toBeLessThanOrEqual(1);
    }
  });

  it("fades on a smooth curve from full to nothing (no visible edge)", () => {
    expect(FALLOFF[0]).toBe(1);
    expect(FALLOFF[FALLOFF.length - 1]).toBe(0);
    for (let i = 1; i < FALLOFF.length; i++) expect(FALLOFF[i]).toBeLessThan(FALLOFF[i - 1]);
  });

  it("keeps every field near its home and its size within the morph range over ten minutes", () => {
    for (const p of PATHS) {
      for (let t = 0; t < 600; t += 7.3) {
        const s = blobAt(p, t, 1000, 600);
        expect(Math.abs(s.x / 1000 - p.fx)).toBeLessThanOrEqual(p.ax[0] + p.ax[1] + 1e-9);
        expect(Math.abs(s.y / 600 - p.fy)).toBeLessThanOrEqual(p.ay[0] + p.ay[1] + 1e-9);
        const R = p.r * 1000;
        expect(s.rx).toBeGreaterThanOrEqual(R * (1 - p.morph) - 1e-6);
        expect(s.rx).toBeLessThanOrEqual(R * (1 + p.morph) + 1e-6);
        expect(s.alpha).toBeGreaterThan(0.7);
        expect(s.alpha).toBeLessThanOrEqual(1);
      }
    }
  });

  it("moves: the field is not the same a few seconds later", () => {
    const a = blobAt(PATHS[0], 0, 1000, 600);
    const b = blobAt(PATHS[0], 5, 1000, 600);
    expect(Math.hypot(a.x - b.x, a.y - b.y)).toBeGreaterThan(1);
  });

  it("paints into a small canvas, about an eighth of the screen", () => {
    expect(canvasSize(1440, 900)).toEqual([180, 113]);
    expect(canvasSize(390, 844)).toEqual([74, 160]);
    const [w, h] = canvasSize(100, 50);
    expect(w).toBe(100);
    expect(h).toBe(50);
  });

  it("does nothing (and does not throw) without a canvas context", () => {
    const c = document.createElement("canvas");
    vi.spyOn(c, "getContext").mockReturnValue(null);
    const stop = startAurora(c);
    expect(() => stop()).not.toThrow();
  });

  it("paints a first frame at once, starts the motion loop, and stops cleanly", () => {
    const grad = { addColorStop: vi.fn() };
    const ctx = {
      createLinearGradient: vi.fn(() => grad), createRadialGradient: vi.fn(() => grad), fillRect: vi.fn(),
      save: vi.fn(), restore: vi.fn(), translate: vi.fn(), rotate: vi.fn(), scale: vi.fn(),
      globalCompositeOperation: "source-over", fillStyle: "",
    };
    const c = document.createElement("canvas");
    vi.spyOn(c, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
    const raf = vi.spyOn(window, "requestAnimationFrame").mockImplementation(() => 1);
    const caf = vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {});
    const stop = startAurora(c, { scroll: true });
    expect(c.dataset.ready).toBe("1");
    expect(ctx.fillRect).toHaveBeenCalled();
    expect(raf).toHaveBeenCalledTimes(1); // the motion loop started
    stop();
    expect(caf).toHaveBeenCalled();
    raf.mockRestore();
    caf.mockRestore();
  });

  it("renders a decorative backdrop hidden from assistive technology", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    const { container, unmount } = render(createElement(Backdrop, { scroll: true }));
    const el = container.querySelector(".ido-backdrop");
    expect(el?.getAttribute("aria-hidden")).toBe("true");
    expect(el?.querySelector("canvas.ido-aurora")).not.toBeNull();
    expect(el?.querySelector(".ido-grain")).not.toBeNull();
    unmount();
  });
});
