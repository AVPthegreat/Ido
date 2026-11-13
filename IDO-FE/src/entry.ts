// Which page the site shows: the landing page at "/", the review dashboard at "/dashboard".
// Old dashboard links were "/#/<section>"; they are sent on to "/dashboard#/<section>".

export type Entry = { page: "landing" | "dashboard"; redirect?: string };

export function pickEntry(pathname: string, hash: string): Entry {
  const path = pathname.replace(/\/+$/, "") || "/";
  if (path === "/dashboard" || path.startsWith("/dashboard/")) return { page: "dashboard" };
  if (path === "/" && hash.startsWith("#/")) return { page: "dashboard", redirect: "/dashboard" + hash };
  return { page: "landing" };
}
