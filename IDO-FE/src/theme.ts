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

export function applyTheme(): Theme {
  let stored: string | null = null;
  try {
    stored = localStorage.getItem(KEY);
  } catch {
    /* storage blocked: fall back to the default */
  }
  const theme = pickTheme(window.location.search, stored);
  try {
    localStorage.setItem(KEY, theme);
  } catch {
    /* ignore */
  }
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="color-scheme"]')?.setAttribute("content", theme === "clay" ? "light" : "dark");
  return theme;
}
