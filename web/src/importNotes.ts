import type { ImportResult } from "./api";

/**
 * What the last import of each data set said ("3 repeated rows left out", "a Total row was left out"). The engine
 * returns these notes only with the import itself, so this browser keeps the latest ones per data set.
 */
const KEY = "rc-import-notes";
export type ImportNotes = { at: string; notes: string[] };

function load(): Record<string, ImportNotes> {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? "{}");
    return v && typeof v === "object" ? v : {};
  } catch {
    return {};
  }
}

/** Keep the notes of these results, replacing what an earlier import of the same data set said. */
export function rememberImport(results: ImportResult[], at = new Date().toISOString()): void {
  const all = load();
  const byTable = new Map<string, string[]>();
  for (const r of results) {
    if (!r.table || r.outcome === "error" || r.outcome === "waiting") continue;
    byTable.set(r.table, [...(byTable.get(r.table) ?? []), ...(r.notes ?? [])]);
  }
  for (const [table, notes] of byTable) all[table] = { at, notes: [...new Set(notes)] };
  try {
    localStorage.setItem(KEY, JSON.stringify(all));
  } catch {
    /* storage can be blocked: the notes are still shown right after the import */
  }
}

export const importNotes = (table: string): ImportNotes | null => {
  const n = load()[table];
  return n && n.notes.length ? n : null;
};
