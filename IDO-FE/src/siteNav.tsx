import type { ReactNode } from "react";

// The one navbar of the public site: the landing page ("/") and the public pages (PublicShell on
// "/dashboard#/…"). Every link goes to a page; sections inside a page are reached by scrolling or
// by the page's own "jump to" row, never from this bar. The hrefs are absolute ("/dashboard#/…"),
// so they work the same from "/" (a page load) and from "/dashboard" (only the hash changes).

export type SitePage = { path: string; label: string };

export const PUBLIC_PAGES: SitePage[] = [
  { path: "benchmark", label: "Benchmark" },
  { path: "how-it-works", label: "How it works" },
  { path: "configuration", label: "Configuration" },
  { path: "concepts", label: "Concepts" },
];

export const pageHref = (path: string) => `/dashboard#/${path}`;
export const DASHBOARD_HREF = "/dashboard";

export function SiteNav({
  current,
  pages = PUBLIC_PAGES,
  linkHref = pageHref,
  action,
}: {
  /** The page being shown (its path), marked with aria-current. */
  current?: string;
  pages?: SitePage[];
  linkHref?: (path: string) => string;
  /** The button at the right end. Default (undefined): "Open dashboard"; null: no button. */
  action?: ReactNode | null;
}) {
  return (
    <nav aria-label="Main" className={`lp-nav lp-sitenav${pages === PUBLIC_PAGES ? " lp-sitenav--public" : ""}`}>
      <a className="lp-logo" href="/" aria-label="Ido home page">
        Ido
      </a>
      <div className="lp-sitenav-links">
        {pages.map(({ path, label }) => (
          <a key={path} className="lp-navlink" href={linkHref(path)} aria-current={current === path ? "page" : undefined}>
            {label}
          </a>
        ))}
      </div>
      {action === undefined ? (
        <a className="lp-btn lp-btn--sm" href={DASHBOARD_HREF}>
          Open dashboard <span aria-hidden="true">→</span>
        </a>
      ) : (
        action
      )}
    </nav>
  );
}
