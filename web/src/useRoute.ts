import { useCallback, useEffect, useState } from "react";

/** The current path, a way to go somewhere (`to` may carry a query string), and the current query string. */
export function usePath(): [string, (to: string) => void, string] {
  const [loc, setLoc] = useState(() => ({ path: location.pathname, search: location.search }));
  useEffect(() => {
    const onPop = () => setLoc({ path: location.pathname, search: location.search });
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  const go = useCallback((to: string) => {
    history.pushState(null, "", to);
    setLoc({ path: location.pathname, search: location.search });
  }, []);
  return [loc.path, go, loc.search];
}
