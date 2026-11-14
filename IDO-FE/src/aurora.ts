// The living colour field behind every page (Ido UI v2.1, 14 Nov 2026).
//
// Seven very soft colour fields per palette (one a long ribbon of light) drift, breathe, stretch and slowly turn on long loops.
// Each field fades out on a Gaussian curve (no edge anywhere), and they mix with "screen" so the
// overlaps glow like light instead of stacking like paper. The field is painted into a tiny canvas
// (about 1/8 of the screen) that the browser stretches to full size: the stretch itself is a free,
// perfect blur, and a frame costs seven gradient fills on ~180 x 110 pixels plus one small texture
// upload, far cheaper than moving six full-screen blurred layers. A fine grain layer on top (CSS)
// hides colour banding.
//
// Motion: every value is a sum of sines with unrelated periods (14 s to 59 s; slow turns of 54 s to 2 min), so the loop never
// visibly repeats. One requestAnimationFrame loop drives everything; it stops while the tab is
// hidden, and under prefers-reduced-motion it never starts (one still frame is painted instead).
// Pointer parallax (fine pointers only) and scroll parallax (landing page) are eased in the loop.

import { currentPalette, type Palette } from "./palette";

type RGB = readonly [number, number, number];

/** Where a field sits and how it moves. Shared by every palette, so a switch only recolours. */
export interface BlobPath {
  /** Home position, as a fraction of the width and height. */
  fx: number;
  fy: number;
  /** Radius (where the field reaches zero) as a fraction of the larger screen side. */
  r: number;
  /** Drift: two sines per axis, amplitudes as fractions of the width / height, periods in seconds. */
  ax: readonly [number, number];
  px: readonly [number, number];
  ay: readonly [number, number];
  py: readonly [number, number];
  /** Seconds per full turn (negative turns the other way). */
  spin: number;
  /** How much the field stretches into an ellipse (0.2 = up to 20%), and over how many seconds. */
  morph: number;
  pm: number;
  /** Phase offset, so fields with similar periods do not move in step. */
  ph: number;
  /** Parallax depth: 0 stays still, 1 moves the most with the pointer and the scroll. */
  depth: number;
  /** Height-to-width ratio; under 1 is a long, ribbon-like band of light. Default 1. */
  ar?: number;
}

export const PATHS: readonly BlobPath[] = [
  { fx: 0.06, fy: 0.04, r: 0.62, ax: [0.084, 0.036], px: [33, 18], ay: [0.072, 0.036], py: [30, 15], spin: 66, morph: 0.22, pm: 29, ph: 0.0, depth: 0.35 },
  { fx: 0.96, fy: 0.1, r: 0.56, ax: [0.072, 0.036], px: [38, 23], ay: [0.096, 0.036], py: [25, 14], spin: -78, morph: 0.25, pm: 34, ph: 1.7, depth: 0.55 },
  { fx: 0.86, fy: 0.98, r: 0.62, ax: [0.096, 0.036], px: [42, 17], ay: [0.072, 0.048], py: [34, 22], spin: 57, morph: 0.2, pm: 39, ph: 3.1, depth: 0.45 },
  { fx: 0.08, fy: 0.94, r: 0.5, ax: [0.084, 0.048], px: [47, 25], ay: [0.084, 0.036], py: [30, 18], spin: -71, morph: 0.24, pm: 26, ph: 4.4, depth: 0.7 },
  { fx: 0.52, fy: 0.55, r: 0.4, ax: [0.192, 0.06], px: [49, 20], ay: [0.144, 0.06], py: [38, 17], spin: 54, morph: 0.3, pm: 22, ph: 2.3, depth: 1.0 },
  { fx: 0.42, fy: 0.12, r: 0.36, ax: [0.144, 0.048], px: [54, 26], ay: [0.072, 0.036], py: [33, 14], spin: -63, morph: 0.28, pm: 31, ph: 5.2, depth: 0.85 },
  // The aurora ribbon: a long band of light that slowly swings across the page.
  { fx: 0.55, fy: 0.62, r: 0.72, ax: [0.096, 0.036], px: [58, 23], ay: [0.12, 0.036], py: [42, 18], spin: -121, morph: 0.18, pm: 37, ph: 0.9, depth: 0.6, ar: 0.24 },
];

export interface Field {
  /** Top, middle and bottom of the base wash. */
  base: readonly [RGB, RGB, RGB];
  /** One colour and peak opacity per path above. */
  blobs: readonly (readonly [RGB, number])[];
  /** Darkens the fields (not the base) so white text on the glass stays AA. */
  dim: number;
}

export const FIELDS: Record<Palette, Field> = {
  // Navy deep water, electric cyan light, an emerald glow from below and an aqua ribbon.
  ocean: {
    base: [[2, 14, 38], [2, 8, 24], [1, 14, 20]],
    blobs: [
      [[0, 150, 199], 0.95],
      [[37, 84, 235], 0.85],
      [[0, 200, 140], 0.8],
      [[0, 170, 210], 0.55],
      [[34, 211, 238], 0.28],
      [[14, 90, 170], 0.5],
      [[45, 230, 210], 0.34],
    ],
    dim: 0.68,
  },
  // Deep plum dusk, magenta, coral and a low amber sun.
  sunset: {
    base: [[34, 8, 44], [22, 6, 30], [34, 10, 20]],
    blobs: [
      [[200, 20, 110], 0.9],
      [[255, 110, 90], 0.6],
      [[255, 165, 20], 0.6],
      [[120, 20, 150], 0.85],
      [[236, 72, 153], 0.3],
      [[90, 20, 140], 0.6],
      [[255, 120, 100], 0.3],
    ],
    dim: 0.78,
  },
  // Graphite with silver frost and one electric-blue accent. Deliberately quiet.
  ice: {
    base: [[22, 24, 28], [11, 12, 14], [7, 8, 10]],
    blobs: [
      [[210, 220, 232], 0.16],
      [[37, 99, 235], 0.5],
      [[100, 116, 139], 0.2],
      [[148, 163, 184], 0.1],
      [[226, 232, 240], 0.06],
      [[190, 200, 215], 0.12],
      [[200, 215, 235], 0.09],
    ],
    dim: 0.85,
  },
};

/** Gaussian falloff, sampled: opacity at 0%, 10%, ... 100% of the radius (exp(-4.6 t^2), last stop 0). */
export const FALLOFF = [1, 0.955, 0.832, 0.661, 0.479, 0.317, 0.191, 0.105, 0.053, 0.024, 0];

const TAU = Math.PI * 2;
const wave = (t: number, period: number, phase: number) => Math.sin((TAU * t) / period + phase);

export interface BlobState {
  x: number;
  y: number;
  rx: number;
  ry: number;
  angle: number;
  alpha: number;
}

/** Where path p is at time t (seconds), in pixels of a w x h surface. Pure, so it can be tested. */
export function blobAt(p: BlobPath, t: number, w: number, h: number): BlobState {
  const x = (p.fx + p.ax[0] * wave(t, p.px[0], p.ph) + p.ax[1] * wave(t, p.px[1], p.ph * 1.3 + 1)) * w;
  const y = (p.fy + p.ay[0] * wave(t, p.py[0], p.ph + 2) + p.ay[1] * wave(t, p.py[1], p.ph * 0.7 + 4)) * h;
  const R = p.r * Math.max(w, h);
  const m = wave(t, p.pm, p.ph);
  const m2 = wave(t, p.pm * 1.618, p.ph + 1.2);
  return {
    x,
    y,
    rx: R * (1 + p.morph * m),
    ry: R * (p.ar ?? 1) * (1 - p.morph * 0.8 * m2),
    angle: (TAU * t) / p.spin + p.ph,
    alpha: 0.86 + 0.14 * wave(t, p.pm * 1.37, p.ph + 0.5),
  };
}

/** Pixels of canvas per pixel of screen: the canvas is about 1/8 of the screen, never tiny. */
export function canvasSize(cssW: number, cssH: number): [number, number] {
  const k = Math.min(1, Math.max(1 / 8, 160 / Math.max(cssW, cssH, 1)));
  return [Math.max(16, Math.round(cssW * k)), Math.max(16, Math.round(cssH * k))];
}

const mix = (a: number, b: number, k: number) => a + (b - a) * k;

interface Live {
  base: [number, number, number][];
  blobs: [number, number, number, number][];
  dim: number;
}

function liveOf(f: Field): Live {
  return {
    base: f.base.map((c) => [...c] as [number, number, number]),
    blobs: f.blobs.map(([c, a]) => [c[0], c[1], c[2], a] as [number, number, number, number]),
    dim: f.dim,
  };
}

const rgb = (c: readonly number[], k = 1) => `rgb(${Math.round(c[0] * k)} ${Math.round(c[1] * k)} ${Math.round(c[2] * k)}`;

/** Paint one frame. Offsets (pointer / scroll parallax) are in canvas pixels, scaled by depth. */
function paint(ctx: CanvasRenderingContext2D, w: number, h: number, live: Live, t: number, ox: number, oy: number, gain: number) {
  ctx.globalCompositeOperation = "source-over";
  const lin = ctx.createLinearGradient(0, 0, w * 0.3, h);
  lin.addColorStop(0, rgb(live.base[0]));
  lin.addColorStop(0.55, rgb(live.base[1]));
  lin.addColorStop(1, rgb(live.base[2]));
  ctx.fillStyle = lin;
  ctx.fillRect(0, 0, w, h);
  ctx.globalCompositeOperation = "screen";
  for (let i = 0; i < PATHS.length; i++) {
    const p = PATHS[i];
    const [r, g, b, a] = live.blobs[i];
    const s = blobAt(p, t, w, h);
    const peak = a * s.alpha * gain;
    if (peak < 0.005) continue;
    const grad = ctx.createRadialGradient(0, 0, 0, 0, 0, 1);
    const col = `${Math.round(r * live.dim)} ${Math.round(g * live.dim)} ${Math.round(b * live.dim)}`;
    for (let k = 0; k < FALLOFF.length; k++) grad.addColorStop(k / (FALLOFF.length - 1), `rgb(${col} / ${(peak * FALLOFF[k]).toFixed(4)})`);
    ctx.save();
    ctx.translate(s.x + ox * p.depth, s.y + oy * p.depth);
    ctx.rotate(s.angle);
    ctx.scale(s.rx, s.ry);
    ctx.fillStyle = grad;
    ctx.fillRect(-1, -1, 2, 2);
    ctx.restore();
  }
  // A soft vignette gives the field depth: the light sits in the room, the corners fall away.
  ctx.globalCompositeOperation = "source-over";
  const vig = ctx.createRadialGradient(w / 2, h * 0.45, 0, w / 2, h * 0.45, Math.hypot(w, h) * 0.62);
  vig.addColorStop(0, "rgb(0 0 0 / 0)");
  vig.addColorStop(0.55, "rgb(0 0 0 / 0.04)");
  vig.addColorStop(1, "rgb(0 0 0 / 0.38)");
  ctx.fillStyle = vig;
  ctx.fillRect(0, 0, w, h);
}

function prefersReducedMotion(): boolean {
  try {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

export interface AuroraOptions {
  /** Parallax with the page scroll (the landing page). */
  scroll?: boolean;
  /** 0-1: how strong the light is. The landing shows the full field (1); the dashboard, where text
   *  sits straight on the field, runs quieter so it stays readable (and AA) wherever the light drifts. */
  intensity?: number;
}

/** Start the field on a canvas. Returns a stop function (React effect clean-up). */
export function startAurora(canvas: HTMLCanvasElement, opts: AuroraOptions = {}): () => void {
  let ctx: CanvasRenderingContext2D | null = null;
  try {
    ctx = canvas.getContext("2d", { alpha: false });
  } catch {
    ctx = null;
  }
  if (!ctx) return () => {}; // no canvas (tests, very old browsers): the CSS gradient underneath stays
  const c = ctx;
  const gain = Math.min(1, Math.max(0, opts.intensity ?? 1));

  let target = FIELDS[currentPalette()];
  const live = liveOf(target);
  let w = 0;
  let h = 0;
  let scale = 1; // canvas pixels per CSS pixel
  let t = 0; // own clock, so a hidden tab does not jump the field when it comes back
  let last = 0;
  let raf = 0;
  let reduced = prefersReducedMotion();
  const fine = (() => {
    try {
      return window.matchMedia("(pointer: fine)").matches;
    } catch {
      return false;
    }
  })();
  // Parallax, in CSS pixels: target and eased current value.
  let pxT = 0, pyT = 0, px = 0, py = 0, sT = 0, s = 0;

  const resize = () => {
    const [cw, ch] = canvasSize(window.innerWidth, window.innerHeight);
    if (cw !== w || ch !== h) {
      w = canvas.width = cw;
      h = canvas.height = ch;
    }
    scale = w / Math.max(1, window.innerWidth);
  };

  const frame = () => {
    // Pointer: up to 22 px at depth 1. Scroll: the fields rise at up to 12% of the scroll, capped.
    const sy = opts.scroll ? -Math.min(s, 2400) * 0.12 : 0;
    paint(c, w, h, live, t, px * 22 * scale, (py * 22 + sy) * scale, gain);
  };

  const tick = (now: number) => {
    const dt = last ? Math.min(0.05, (now - last) / 1000) : 0;
    last = now;
    t += dt;
    const k = 1 - Math.exp(-dt * 2.2); // eased follow, about half a second
    px = mix(px, pxT, k);
    py = mix(py, pyT, k);
    s = mix(s, sT, 1 - Math.exp(-dt * 4));
    const kc = 1 - Math.exp(-dt * 3); // palette cross-fade
    for (let i = 0; i < 3; i++) for (let j = 0; j < 3; j++) live.base[i][j] = mix(live.base[i][j], target.base[i][j], kc);
    for (let i = 0; i < live.blobs.length; i++) {
      const [col, a] = target.blobs[i];
      for (let j = 0; j < 3; j++) live.blobs[i][j] = mix(live.blobs[i][j], col[j], kc);
      live.blobs[i][3] = mix(live.blobs[i][3], a, kc);
    }
    live.dim = mix(live.dim, target.dim, kc);
    frame();
    raf = requestAnimationFrame(tick);
  };

  const start = () => {
    if (raf || reduced || document.hidden) return;
    last = 0;
    raf = requestAnimationFrame(tick);
  };
  const stop = () => {
    if (raf) cancelAnimationFrame(raf);
    raf = 0;
  };
  const still = () => {
    Object.assign(live, liveOf(target));
    frame();
  };

  const onVisibility = () => (document.hidden ? stop() : start());
  const onResize = () => {
    resize();
    if (!raf) frame();
  };
  const onPalette = () => {
    target = FIELDS[currentPalette()];
    if (!raf) still();
  };
  const onPointer = (e: PointerEvent) => {
    pxT = (e.clientX / window.innerWidth) * 2 - 1;
    pyT = (e.clientY / window.innerHeight) * 2 - 1;
  };
  const onScroll = () => {
    sT = window.scrollY;
  };
  let mq: MediaQueryList | null = null;
  const onMotionPref = () => {
    reduced = prefersReducedMotion();
    if (reduced) {
      stop();
      px = py = pxT = pyT = 0;
      still();
    } else start();
  };

  resize();
  sT = s = opts.scroll ? window.scrollY : 0;
  still();
  canvas.dataset.ready = "1"; // fades the canvas in over the CSS fallback
  // Once the fade is over, drop the still CSS copy underneath: the canvas is opaque, and a hidden
  // full-screen filtered layer still costs time in every composited frame.
  const done = window.setTimeout(() => (canvas.dataset.ready = "2"), 1400);
  start();
  document.addEventListener("visibilitychange", onVisibility);
  window.addEventListener("resize", onResize);
  window.addEventListener("ido:palette", onPalette);
  if (fine) window.addEventListener("pointermove", onPointer, { passive: true });
  if (opts.scroll) window.addEventListener("scroll", onScroll, { passive: true });
  try {
    mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    mq.addEventListener("change", onMotionPref);
  } catch {
    mq = null;
  }

  return () => {
    stop();
    window.clearTimeout(done);
    document.removeEventListener("visibilitychange", onVisibility);
    window.removeEventListener("resize", onResize);
    window.removeEventListener("ido:palette", onPalette);
    window.removeEventListener("pointermove", onPointer);
    window.removeEventListener("scroll", onScroll);
    mq?.removeEventListener("change", onMotionPref);
  };
}
