import type { ReactNode } from "react";
import { href, useRoute } from "../lib";
import { useLandingTheme } from "../lp";

// The page frame for the pages anyone can open without a key (How Ido works, Benchmark, Concepts).
// It wears the same yellow / ink / cream look as the landing page and sign-in. Signed-in people
// keep the dashboard frame (components/Layout.tsx); the page content is the same either way.
const LINKS = [
  { path: "how-it-works", label: "How it works" },
  { path: "benchmark", label: "Benchmark" },
  { path: "concepts", label: "Concepts" },
];

export function PublicShell({ children }: { children: ReactNode }) {
  useLandingTheme();
  const route = useRoute();
  const current = route.path[0];
  return (
    <div className="lp lp-pub lp-grid">
      <a className="lp-skip" href="#main">
        Skip to content
      </a>
      <nav aria-label="Main" className="lp-nav">
        <a className="lp-logo" href="/" aria-label="Ido home page">
          Ido
        </a>
        {LINKS.map(({ path, label }) => (
          <a key={path} className="lp-navlink" href={href(`/${path}`)} aria-current={current === path ? "page" : undefined}>
            {label}
          </a>
        ))}
        <a className="lp-btn lp-btn--sm" href={href("/repositories")}>
          Sign in
        </a>
      </nav>
      <main id="main" tabIndex={-1} className="lp-pub-main">
        {children}
      </main>
      <footer className="lp-pub-foot">
        <p>Finds the bug. Proves it.</p>
        <p>Ido helps the reviewer; a human always makes the merge decision.</p>
      </footer>
    </div>
  );
}
