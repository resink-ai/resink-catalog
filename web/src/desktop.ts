import { useLayoutEffect } from "react";
import { api, type ImportResult, type Source } from "./api";

/**
 * What the desktop app adds to the page (the shell side is built in `desktop/`). In a plain browser none of this
 * exists and the app falls back to typing a path.
 *  - `window.resinkDesktop.pickPath(kind)`: the system's own window to choose a folder or a file; null = cancelled.
 *  - window event `resink:paths-dropped` with `detail: string[]`: files or folders dropped on the window.
 */
export type ResinkDesktop = { pickPath: (kind: "folder" | "file") => Promise<string | null> };
declare global {
  interface Window {
    resinkDesktop?: ResinkDesktop;
  }
}
export const DROPPED = "resink:paths-dropped";

export const desktop = (): ResinkDesktop | null => (typeof window !== "undefined" && window.resinkDesktop?.pickPath ? window.resinkDesktop : null);

/**
 * Call `onPaths` with the paths dropped on the desktop window while the calling screen is shown. The listener is
 * attached with the screen itself (a layout effect), not a moment after it is painted: a drop that comes as soon as
 * the screen shows would otherwise be lost.
 */
export function useDroppedPaths(onPaths: (paths: string[]) => void) {
  useLayoutEffect(() => {
    const on = (e: Event) => {
      const paths = (e as CustomEvent<unknown>).detail;
      if (Array.isArray(paths)) {
        const clean = paths.filter((p): p is string => typeof p === "string" && p.trim() !== "");
        if (clean.length) onPaths(clean);
      }
    };
    window.addEventListener(DROPPED, on);
    return () => window.removeEventListener(DROPPED, on);
  }, [onPaths]);
}

export type Added = { kind: "folder"; path: string; files: Source[] } | { kind: "file"; path: string; results: ImportResult[] };

/**
 * Add one place: a folder is looked at (nothing imported until the user says so); a file is imported at once.
 * When the kind is not known (typed or dropped), it is tried as a folder first.
 */
export async function addPlace(path: string, kind?: "folder" | "file", hold?: (file: string) => Promise<boolean>): Promise<Added> {
  if (kind !== "file") {
    try {
      return { kind: "folder", path, files: await api.addFolder(path) };
    } catch (e) {
      if (kind === "folder" || !/not a folder/i.test((e as Error).message)) throw e;
    }
  }
  // a file is imported at once, unless `hold` keeps it back (it would replace rows: the page asks first)
  if (hold && (await hold(path))) return { kind: "file", path, results: [] };
  return { kind: "file", path, results: await api.importFile(path) };
}
