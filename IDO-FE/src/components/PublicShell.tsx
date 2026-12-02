import type { ReactNode } from "react";
import { href, useRoute } from "../lib";
import { useLandingTheme } from "../lp";

// The page frame for every page: the landing page's yellow, ink and cream look. Used by the
// signed-out public pages (How Ido works, Benchmark, Concepts) and by the signed-in dashboard
// (components/Layout.tsx), so the whole product reads as one piece.
export type ShellLink = { path: string; label: string };

const PUBLIC_LINKS: ShellLink[] = [
  { path: "how-it-works", label: "How it works" },
  { path: "benchmark", label: "Benchmark" },
  { path: "configuration", label: "Configuration" },
  { path: "concepts", label: "Concepts" },
];

export function PublicShell({
  children,
  links = PUBLIC_LINKS,
  account,
  dashboard = false,
}: {
  children: ReactNode;
  links?: ShellLink[];
  /** Signed in: the person's login, role and sign-out. Signed out: the nav shows "Sign in" instead. */
  account?: ReactNode;
  /** Signed-in dashboard pages: same look, a calmer type scale (landing.css .lp-dash). */
  dashboard?: boolean;
}) {
  useLandingTheme();
  const route = useRoute();
  const current = route.path[0];
  return (
    <div className={`lp lp-pub lp-grid${dashboard ? " lp-dash" : ""}`}>
      <a className="lp-skip" href="#main">
        Skip to content
      </a>
      <nav aria-label="Main" className="lp-nav">
        <a className="lp-logo" href="/" aria-label="Ido home page">
          Ido
        </a>
        {links.map(({ path, label }) => (
          <a key={path} className="lp-navlink" href={href(`/${path}`)} aria-current={current === path ? "page" : undefined}>
            {label}
          </a>
        ))}
        {!account && (
          <a className="lp-btn lp-btn--sm" href={href("/repositories")}>
            Sign in
          </a>
        )}
      </nav>
      <main id="main" tabIndex={-1} className="lp-pub-main">
        {account && <div className="lp-account">{account}</div>}
        {children}
      </main>
      <footer className="lp-pub-foot">
        <p>Finds the bug. Proves it.</p>
        <p>Ido helps the reviewer; a human always makes the merge decision.</p>
      </footer>
    </div>
  );
}
