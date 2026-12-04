// What the SQL editor remembers in this browser (no server involved): open tabs and the run history.
export type Tab = { id: string; title: string; sql: string; namespace: string; asOf?: Record<string, string> };
export type HistoryItem = { sql: string; namespace: string; at: number; ms: number; rows: number | null; error: string | null };
const TABS = "resink-catalog.sql-tabs";
const HISTORY = "resink-catalog.sql-history";
export const HISTORY_MAX = 100;

function read<T>(key: string, fallback: T): T {
  try {
    const v = localStorage.getItem(key);
    return v ? (JSON.parse(v) as T) : fallback;
  } catch {
    return fallback;
  }
}
function write(key: string, value: unknown) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* storage is full or blocked: the editor still works, it just does not remember */
  }
}

export const newTab = (n: number, sql = "", namespace = "", title?: string): Tab => ({
  id: Math.random().toString(36).slice(2, 10),
  title: title ?? `Query ${n}`,
  sql,
  namespace,
});

export function loadTabs(): { tabs: Tab[]; active: string } {
  const saved = read<{ tabs: Tab[]; active: string } | null>(TABS, null);
  if (saved && Array.isArray(saved.tabs) && saved.tabs.length > 0) return saved;
  const t = newTab(1);
  return { tabs: [t], active: t.id };
}
export const saveTabs = (tabs: Tab[], active: string) => write(TABS, { tabs, active });

export const loadHistory = (): HistoryItem[] => read<HistoryItem[]>(HISTORY, []);
export function addHistory(item: HistoryItem): HistoryItem[] {
  const list = [item, ...loadHistory().filter((h) => !(h.sql === item.sql && h.namespace === item.namespace))].slice(0, HISTORY_MAX);
  write(HISTORY, list);
  return list;
}
export const clearHistory = () => write(HISTORY, []);

const PLAIN = /^[a-z_][a-z0-9_]*$/;
const RESERVED = new Set(
  "all and any as asc between by case cast check column create cross default delete desc distinct drop else end except exists false fetch for foreign from full group having if in index inner insert intersect into is join key left like limit natural not null offset on or order outer primary references right select set table then to true union unique update user using values when where window with date time timestamp interval year month day hour minute second".split(" "),
);
/** An identifier, quoted only when it has to be: capitals, spaces, a leading digit, or a SQL keyword. */
export function ident(name: string): string {
  return PLAIN.test(name) && !RESERVED.has(name) ? name : `"${name.replace(/"/g, '""')}"`;
}
/** `namespace.table` (the table part may itself contain dots, which are quoted away). */
export function qualified(table: string): string {
  const [ns, ...rest] = table.split(".");
  return `${ident(ns)}.${ident(rest.join("."))}`;
}
