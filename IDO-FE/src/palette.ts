// The colour palette of the glass design: ocean (default), sunset or ice. Chosen from the
// ?palette= URL parameter first (so a shared link shows the same colours), then from this
// browser's saved choice. index.html runs the same rule inline before the page paints, so there
// is no flash of the wrong colours; this module keeps it in sync once React is running.

export const PALETTES = [
  { id: "ocean", label: "Ocean", swatch: "linear-gradient(135deg, #0891b2, #10b981)" },
  { id: "sunset", label: "Sunset", swatch: "linear-gradient(135deg, #be185d, #f59e0b)" },
  { id: "ice", label: "Ice", swatch: "linear-gradient(135deg, #e5e7eb, #2563eb)" },
] as const;
export type Palette = (typeof PALETTES)[number]["id"];

export const DEFAULT_PALETTE: Palette = "ocean";
export const STORAGE_KEY = "ido.palette";

export function isPalette(v: unknown): v is Palette {
  return typeof v === "string" && PALETTES.some((p) => p.id === v);
}

/** The URL parameter wins, then the saved choice, then the default. Unknown values are ignored. */
export function pickPalette(search: string, stored: string | null): Palette {
  const asked = new URLSearchParams(search).get("palette");
  if (isPalette(asked)) return asked;
  if (isPalette(stored)) return stored;
  return DEFAULT_PALETTE;
}

function readStored(): string | null {
  try {
    return localStorage.getItem(STORAGE_KEY);
  } catch {
    return null; // storage blocked (private mode, strict settings): fall back to the default
  }
}

function save(p: Palette) {
  try {
    localStorage.setItem(STORAGE_KEY, p);
  } catch {
    /* storage blocked: the choice lasts for this page only */
  }
}

/** Put the palette on <html>; the default needs no attribute (it is the :root palette). */
export function paint(p: Palette) {
  const root = document.documentElement;
  if (p === DEFAULT_PALETTE) root.removeAttribute("data-palette");
  else root.dataset.palette = p;
}

export function currentPalette(): Palette {
  const v = document.documentElement.dataset.palette;
  return isPalette(v) ? v : DEFAULT_PALETTE;
}

/** Called once at start-up (main.tsx). */
export function applyPalette(): Palette {
  const p = pickPalette(window.location.search, readStored());
  paint(p);
  if (new URLSearchParams(window.location.search).has("palette")) save(p);
  return p;
}

/** The switcher: paint, remember, and keep ?palette= in the address so the link can be shared. */
export function setPalette(p: Palette) {
  paint(p);
  save(p);
  const url = new URL(window.location.href);
  url.searchParams.set("palette", p);
  window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
  window.dispatchEvent(new CustomEvent("ido:palette", { detail: p }));
}
