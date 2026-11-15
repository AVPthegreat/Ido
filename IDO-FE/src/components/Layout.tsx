import type { ReactNode } from "react";
import {
  BookOpen,
  CheckCheck,
  FolderGit2,
  GitPullRequest,
  Gauge,
  GraduationCap,
  History,
  LogIn,
  LogOut,
  Users,
  Wallet,
  Workflow,
} from "lucide-react";
import { useSession } from "../session";
import { Backdrop } from "./Backdrop";
import { PaletteSwitcher } from "./PaletteSwitcher";
import { href, useRoute } from "../lib";

export const NAV = [
  { path: "repositories", label: "Repositories", icon: FolderGit2 },
  { path: "pulls", label: "Pull requests", icon: GitPullRequest },
  { path: "audit", label: "Audit trail", icon: History },
  { path: "usage", label: "Usage", icon: Wallet },
  { path: "team", label: "Team", icon: Users },
  { path: "acceptance", label: "Acceptance", icon: CheckCheck },
  { path: "teaching", label: "Teaching", icon: GraduationCap },
  { path: "benchmark", label: "Benchmark", icon: Gauge },
  { path: "how-it-works", label: "How Ido works", icon: Workflow },
];

const CONCEPTS_NAV = { path: "concepts", label: "Concepts", icon: BookOpen };

const ROLE_LABEL: Record<string, string> = {
  REPO_ADMIN: "Admin",
  REVIEWER: "Reviewer",
  VIEWER: "Viewer",
};

export function Layout({ children }: { children: ReactNode }) {
  const { me, signOut } = useSession();
  const route = useRoute();
  const current = route.path[0] ?? "repositories";
  // signed out: the public pages only (the concept glossary is linked from teaching-mode comments)
  const nav = me
    ? NAV
    : [...NAV.filter((n) => n.path === "how-it-works" || n.path === "benchmark"), CONCEPTS_NAV];
  const links = (compact: boolean) =>
    nav.map(({ path, label, icon: Icon }) => (
      <a
        key={path}
        href={href(`/${path}`)}
        aria-current={current === path ? "page" : undefined}
        className={`nav-link${compact ? " shrink-0" : ""}`}
      >
        <Icon aria-hidden size={15} />
        {label}
      </a>
    ));
  return (
    <div className="relative min-h-full">
      <Backdrop calm />
      <a href="#main" className="skip-link">
        Skip to content
      </a>
      <header className="sticky top-0 z-20 ido-header">
        <div className="mx-auto flex max-w-6xl items-center gap-3 px-4 py-3 sm:px-6">
          <a href="/" className="flex items-baseline gap-2 rounded-md" aria-label="Ido home page">
            <span className="wordmark text-2xl font-semibold tracking-tight text-fg">Ido</span>
            <span className="eyebrow hidden sm:inline">Review dashboard</span>
          </a>
          <nav aria-label="Main" className="ml-4 hidden gap-1 lg:flex">
            {links(false)}
          </nav>
          <div className="ml-auto flex items-center gap-2 text-sm">
            <PaletteSwitcher />
            {me ? (
              <>
                <span className="hidden items-center gap-2 rounded-full border border-fg/12 bg-fg/[0.04] py-1 pl-1 pr-3 text-fg/80 sm:inline-flex">
                  <span
                    aria-hidden
                    className="grid size-6 place-items-center rounded-full bg-fg/15 text-[11px] font-semibold uppercase text-fg"
                  >
                    {me.login.slice(0, 1)}
                  </span>
                  {me.login}
                  <span className="text-[10px] uppercase tracking-[0.18em] text-fg/80">
                    {ROLE_LABEL[me.role] ?? me.role}
                  </span>
                </span>
                <button type="button" className="btn-ghost" onClick={signOut}>
                  <LogOut aria-hidden size={15} />
                  <span>Sign out</span>
                </button>
              </>
            ) : (
              <a className="btn-secondary" href={href("/repositories")}>
                <LogIn aria-hidden size={15} /> Sign in
              </a>
            )}
          </div>
        </div>
        {/* smaller screens: the same links in a scrollable row */}
        <nav
          aria-label="Main (compact)"
          className="flex gap-1 overflow-x-auto border-t border-fg/10 px-3 py-2 [scrollbar-width:none] lg:hidden"
        >
          {links(true)}
        </nav>
      </header>
      <main id="main" tabIndex={-1} className="mx-auto max-w-6xl px-4 py-8 outline-none sm:px-6 sm:py-10">
        {children}
      </main>
      <footer className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-2 border-t border-fg/10 px-4 py-6 text-xs text-fg/80 sm:px-6">
        <p>
          <span className="uppercase tracking-[0.2em]">Beyond linting. Into reasoning.</span>
        </p>
        <p>Ido helps the reviewer; a human always makes the merge decision.</p>
      </footer>
    </div>
  );
}
