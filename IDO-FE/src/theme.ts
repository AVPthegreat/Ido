// Which visual concept the site shows (UI v2, 13 Nov 2026): "glass" (default) or "clay".
// ?theme=clay (or glass) picks one and remembers it in this browser; nothing else changes.

export const THEMES = ["glass", "clay"] as const;
export type Theme = (typeof THEMES)[number];

const KEY = "ido.theme";

export function pickTheme(search: string, stored: string | null): Theme {
  const asked = new URLSearchParams(search).get("theme");
  if (asked && (THEMES as readonly string[]).includes(asked)) return asked as Theme;
  if (stored && (THEMES as readonly string[]).includes(stored)) return stored as Theme;
  return "glass";
}

export const PALETTES = ["aurora", "ocean", "sunset", "ice"] as const;
export type Palette = (typeof PALETTES)[number];
const PKEY = "ido.palette";

/** Colour palette of the glass theme: ?palette=ocean|sunset|ice (aurora is the default). */
export function pickPalette(search: string, stored: string | null): Palette {
  const asked = new URLSearchParams(search).get("palette");
  if (asked && (PALETTES as readonly string[]).includes(asked)) return asked as Palette;
  if (stored && (PALETTES as readonly string[]).includes(stored)) return stored as Palette;
  return "aurora";
}

export function applyTheme(): Theme {
  let stored: string | null = null;
  let storedPalette: string | null = null;
  try {
    stored = localStorage.getItem(KEY);
    storedPalette = localStorage.getItem(PKEY);
  } catch {
    /* storage blocked: fall back to the default */
  }
  const theme = pickTheme(window.location.search, stored);
  const palette = pickPalette(window.location.search, storedPalette);
  try {
    localStorage.setItem(KEY, theme);
    localStorage.setItem(PKEY, palette);
  } catch {
    /* ignore */
  }
  document.documentElement.dataset.theme = theme;
  if (theme === "glass" && palette !== "aurora") document.documentElement.dataset.palette = palette;
  else delete document.documentElement.dataset.palette;
  document.querySelector('meta[name="color-scheme"]')?.setAttribute("content", theme === "clay" ? "light" : "dark");
  return theme;
}
