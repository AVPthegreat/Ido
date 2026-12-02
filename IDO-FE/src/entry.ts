// Which page the site shows: the landing page at "/", the review dashboard at "/dashboard".
// Old dashboard links were "/#/<section>"; they are sent on to "/dashboard#/<section>".
// The public pages also have short addresses ("/benchmark", "/how-it-works", "/concepts/<id>"),
// sent on to the same pages ("/dashboard#/benchmark", ...).

const PUBLIC_PAGE = /^\/(benchmark|how-it-works|concepts)(\/[\w-]+)?$/;

export type Entry = { page: "landing" | "dashboard"; redirect?: string };

export function pickEntry(pathname: string, hash: string): Entry {
  const path = pathname.replace(/\/+$/, "") || "/";
  if (path === "/dashboard" || path.startsWith("/dashboard/")) return { page: "dashboard" };
  if (path === "/" && hash.startsWith("#/")) return { page: "dashboard", redirect: "/dashboard" + hash };
  if (PUBLIC_PAGE.test(path)) return { page: "dashboard", redirect: "/dashboard#" + path };
  return { page: "landing" };
}
