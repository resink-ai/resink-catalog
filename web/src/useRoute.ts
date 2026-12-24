import { useCallback, useEffect, useState } from "react";

/**
 * Where each place lives. The old addresses (`/tables`, `/folders`, `/sql`) keep working: links printed by
 * the command line, bookmarks and the server's own links (the overview's problems) are moved to the new ones.
 */
export function canonical(path: string): string {
  if (path === "/tables" || path === "/tables/") return "/data";
  if (path.startsWith("/tables/")) return `/data/${path.slice("/tables/".length)}`;
  if (path === "/folders" || path.startsWith("/folders/")) return "/data/folders";
  if (path === "/sql" || path.startsWith("/sql/")) return "/queries";
  return path;
}

function read() {
  const path = canonical(location.pathname);
  if (path !== location.pathname) history.replaceState(history.state, "", path + location.search + location.hash);
  return { path, search: location.search };
}

/** The current path, a way to go somewhere (`to` may carry a query string), and the current query string. */
export function usePath(): [string, (to: string) => void, string] {
  const [loc, setLoc] = useState(read);
  useEffect(() => {
    const onPop = () => setLoc(read());
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  const go = useCallback((to: string) => {
    history.pushState(null, "", to);
    setLoc(read());
  }, []);
  return [loc.path, go, loc.search];
}
