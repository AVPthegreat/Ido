import type { ReactNode } from "react";
import {
  BookOpen,
  CheckCheck,
  FileSearch,
  FolderGit2,
  GitPullRequest,
  LayoutDashboard,
  Settings2,
  Gauge,
  GraduationCap,
  History,
  LogOut,
  ShieldCheck,
  Users,
  Wallet,
  Workflow,
} from "lucide-react";
import { useSession } from "../session";
import { PublicShell, type ShellLink } from "./PublicShell";

export const NAV = [
  { path: "overview", label: "Overview", icon: LayoutDashboard },
  { path: "repositories", label: "Repositories", icon: FolderGit2 },
  { path: "pulls", label: "Pull requests", icon: GitPullRequest },
  { path: "findings", label: "Findings", icon: FileSearch },
  { path: "usage", label: "Usage", icon: Wallet },
  { path: "acceptance", label: "Acceptance", icon: CheckCheck },
  { path: "trust", label: "Trust", icon: ShieldCheck },
  { path: "audit", label: "Audit trail", icon: History },
  { path: "benchmark", label: "Benchmark", icon: Gauge },
  { path: "teaching", label: "Teaching", icon: GraduationCap },
  { path: "configuration", label: "Configuration", icon: Settings2 },
  { path: "team", label: "Team", icon: Users },
  { path: "how-it-works", label: "How Ido works", icon: Workflow },
];

const CONCEPTS_NAV = { path: "concepts", label: "Concepts", icon: BookOpen };

const ROLE_LABEL: Record<string, string> = {
  REPO_ADMIN: "Admin",
  REVIEWER: "Reviewer",
  VIEWER: "Viewer",
};

/** Every page once signed in (and the public pages' nav if this is ever shown signed out). */
export function Layout({ children }: { children: ReactNode }) {
  const { me, signOut } = useSession();
  // signed out: the public pages only (the concept glossary is linked from teaching-mode comments)
  const nav = me
    ? NAV
    : [...NAV.filter((n) => n.path === "how-it-works" || n.path === "benchmark" || n.path === "configuration"), CONCEPTS_NAV];
  const links: ShellLink[] = nav.map(({ path, label }) => ({ path, label }));
  const account = me ? (
    <>
      <span className="lp-chip">
        <b>{me.login}</b>
        <span>{ROLE_LABEL[me.role] ?? me.role}</span>
      </span>
      <button type="button" className="lp-btn lp-btn--sm lp-btn--paper" onClick={signOut}>
        <LogOut aria-hidden size={15} />
        Sign out
      </button>
    </>
  ) : undefined;
  return (
    <PublicShell links={links} account={account} dashboard={Boolean(me)}>
      {children}
    </PublicShell>
  );
}
