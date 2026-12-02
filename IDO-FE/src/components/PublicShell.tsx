import type { ReactNode } from "react";
import { href, useRoute } from "../lib";
import { useLandingTheme } from "../lp";
import { SiteNav } from "../siteNav";

// The page frame for every page: the landing page's yellow, ink and cream look. Used by the
// signed-out public pages (How Ido works, Benchmark, Concepts) and by the signed-in dashboard
// (components/Layout.tsx), so the whole product reads as one piece.
// Signed out, the nav is the landing page's (src/siteNav.tsx): Benchmark, How it works, Concepts and
// Open dashboard, all real pages. Signed in, Layout passes the dashboard's own links.
export type ShellLink = { path: string; label: string };

export function PublicShell({
  children,
  links,
  account,
  dashboard = false,
}: {
  children: ReactNode;
  links?: ShellLink[];
  /** Signed in: the person's login, role and sign-out. Signed out: the nav shows "Open dashboard" instead. */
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
      {links ? (
        <SiteNav current={current} pages={links} linkHref={(p) => href(`/${p}`)} action={account ? null : undefined} />
      ) : (
        <SiteNav current={current} />
      )}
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
