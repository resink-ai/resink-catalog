import type { Explore, ExploreColumn, ExploreTable, SavedQuery } from "./api";
import { ident, qualified } from "./sqlStore";

/** Three queries made from the person's own tables, shown only when a table has the columns they need. No AI. */
export type Starter = { title: string; sql: string; namespace: string };

const DATE = /^(date|timestamp|timestamptz|timestamp_ns|timestamptz_ns)$/;
const NUMBER = /^(int|integer|long|float|double|decimal\(\d+,\s*\d+\))$/;
const TEXT = /^string$/;
/** Ids and codes are numbers nobody adds up, and every row has its own one. */
const ID = /(^|_)(id|key|code|no|number|zip|postcode|year|month|day)$|^id/i;

const isDate = (c: ExploreColumn) => DATE.test(c.type);
const isAmount = (c: ExploreColumn) => NUMBER.test(c.type) && !ID.test(c.name);
const isGroup = (c: ExploreColumn) => TEXT.test(c.type) && !ID.test(c.name);

function biggest(explore: Explore, fits: (t: ExploreTable) => boolean): ExploreTable | null {
  let best: ExploreTable | null = null;
  for (const ns of explore.namespaces) for (const t of ns.tables) if (fits(t) && (!best || t.rows > best.rows)) best = t;
  return best;
}

// `name` is "folder.table", `table` the table's own name
const label = (t: ExploreTable) => t.table;
const ns = (t: ExploreTable) => t.name.slice(0, t.name.length - t.table.length - 1);

export function starters(explore: Explore | null): Starter[] {
  if (!explore) return [];
  const out: Starter[] = [];
  const dated = biggest(explore, (t) => t.rows > 0 && t.columns.some(isDate));
  if (dated) {
    const d = dated.columns.find(isDate)!;
    out.push({
      title: `Rows per month in ${label(dated)}`,
      namespace: ns(dated),
      sql: `select cast(date_trunc('month', ${ident(d.name)}) as date) as month, count(*) as rows\nfrom ${qualified(dated.name)}\ngroup by month\norder by month`,
    });
  }
  const grouped = biggest(explore, (t) => t.rows > 0 && t.columns.some(isGroup) && t.columns.some(isAmount));
  if (grouped) {
    const g = grouped.columns.find(isGroup)!;
    const a = grouped.columns.find(isAmount)!;
    out.push({
      title: `Top 10 ${g.name} by ${a.name}`,
      namespace: ns(grouped),
      sql: `select ${ident(g.name)}, sum(${ident(a.name)}) as total_${a.name.replace(/\W+/g, "_").toLowerCase()}\nfrom ${qualified(grouped.name)}\ngroup by ${ident(g.name)}\norder by 2 desc\nlimit 10`,
    });
  }
  const summed = biggest(explore, (t) => t.rows > 0 && t.columns.some(isAmount));
  if (summed) {
    const amounts = summed.columns.filter(isAmount).slice(0, 3);
    out.push({
      title: `Totals in ${label(summed)}`,
      namespace: ns(summed),
      sql: `select count(*) as rows${amounts.map((a) => `, sum(${ident(a.name)}) as total_${a.name.replace(/\W+/g, "_").toLowerCase()}`).join("")}\nfrom ${qualified(summed.name)}`,
    });
  }
  return out;
}

/** Saved queries by the folder they read: the folder chosen for them, else the first folder their SQL names. */
export function groupSaved(saved: SavedQuery[], folders: string[]): { folder: string | null; queries: SavedQuery[] }[] {
  const known = new Map(folders.map((f) => [f.toLowerCase(), f]));
  const folderOf = (q: SavedQuery): string | null => {
    if (q.namespace) return known.get(q.namespace.toLowerCase()) ?? q.namespace;
    for (const m of q.sql.matchAll(/(?:"((?:[^"]|"")+)"|([A-Za-z_][\w$]*))\s*\.\s*(?:"|[A-Za-z_])/g)) {
      const f = known.get((m[1] ?? m[2]).replace(/""/g, '"').toLowerCase());
      if (f) return f;
    }
    return null;
  };
  const groups = new Map<string | null, SavedQuery[]>();
  for (const q of [...saved].sort((a, b) => a.name.localeCompare(b.name))) {
    const f = folderOf(q);
    groups.set(f, [...(groups.get(f) ?? []), q]);
  }
  return [...groups.entries()]
    .sort(([a], [b]) => (a === null ? 1 : b === null ? -1 : a.localeCompare(b)))
    .map(([folder, queries]) => ({ folder, queries }));
}
