// Shared assets for the landing page and the sign-in page: the self-hosted fonts, the scoped
// stylesheet (src/landing.css) and a hook that paints the page background while they are shown.
import "@fontsource/fraunces/800.css";
import "@fontsource/fraunces/900.css";
import "@fontsource/hanken-grotesk/400.css";
import "@fontsource/hanken-grotesk/500.css";
import "@fontsource/hanken-grotesk/600.css";
import "@fontsource/dm-mono/400.css";
import "@fontsource/dm-mono/500.css";
import "./landing.css";
import { useEffect } from "react";

/** Adds `lp-root` to <html> while a landing-style page is mounted (light page background, smooth
 *  anchor scrolling) and removes it again on unmount, so the dashboard is never affected. */
export function useLandingTheme(): void {
  useEffect(() => {
    const root = document.documentElement;
    root.classList.add("lp-root");
    return () => root.classList.remove("lp-root");
  }, []);
}
