import type { ReactNode } from "react";
import { FolderGit2, GitPullRequest, Gauge, History, LogOut } from "lucide-react";
import { useSession } from "../session";
import { href, useRoute } from "../lib";

const NAV = [
  { path: "repositories", label: "Repositories", icon: FolderGit2 },
  { path: "pulls", label: "Pull requests", icon: GitPullRequest },
  { path: "audit", label: "Audit trail", icon: History },
  { path: "benchmark", label: "Benchmark", icon: Gauge },
];

export function Layout({ children }: { children: ReactNode }) {
  const { me, signOut } = useSession();
  const route = useRoute();
  const current = route.path[0] ?? "repositories";
  return (
    <div className="min-h-full bg-slate-50 dark:bg-slate-950">
      <a href="#main" className="skip-link">
        Skip to content
      </a>
      <header className="sticky top-0 z-20 border-b border-slate-200 bg-white/90 backdrop-blur dark:border-slate-800 dark:bg-slate-900/90">
        <div className="mx-auto flex max-w-6xl items-center gap-3 px-4 py-2.5">
          <a href={href("/repositories")} className="flex items-center gap-2 font-semibold text-slate-900 dark:text-white">
            <span aria-hidden className="grid size-7 place-items-center rounded-md bg-indigo-600 text-sm font-bold text-white">
              I
            </span>
            Ido
          </a>
          <nav aria-label="Main" className="ml-2 hidden gap-1 md:flex">
            {NAV.map(({ path, label, icon: Icon }) => (
              <a
                key={path}
                href={href(`/${path}`)}
                aria-current={current === path ? "page" : undefined}
                className="nav-link"
              >
                <Icon aria-hidden size={16} />
                {label}
              </a>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-2 text-sm">
            {me && (
              <span className="hidden text-slate-600 sm:inline dark:text-slate-300">
                {me.login} · <span className="text-xs uppercase tracking-wide">{me.role.replace("_", " ").toLowerCase()}</span>
              </span>
            )}
            <button type="button" className="btn-ghost" onClick={signOut}>
              <LogOut aria-hidden size={16} />
              <span>Sign out</span>
            </button>
          </div>
        </div>
        {/* phone navigation: same links, scrollable row */}
        <nav aria-label="Main (compact)" className="flex gap-1 overflow-x-auto border-t border-slate-200 px-2 py-1.5 md:hidden dark:border-slate-800">
          {NAV.map(({ path, label, icon: Icon }) => (
            <a
              key={path}
              href={href(`/${path}`)}
              aria-current={current === path ? "page" : undefined}
              className="nav-link shrink-0"
            >
              <Icon aria-hidden size={16} />
              {label}
            </a>
          ))}
        </nav>
      </header>
      <main id="main" tabIndex={-1} className="mx-auto max-w-6xl px-4 py-6 outline-none">
        {children}
      </main>
      <footer className="mx-auto max-w-6xl px-4 pb-8 text-xs text-slate-500 dark:text-slate-400">
        Ido is a review-support prototype: findings help a human reviewer, who makes the merge decision.
      </footer>
    </div>
  );
}
