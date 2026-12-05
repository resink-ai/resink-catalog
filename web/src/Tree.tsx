import { useMemo, useState } from "react";
import type { Explore, ExploreTable } from "./api";

/** Why a table matched the search, or null when it did not. Every word must match something about the table. */
export function matchTable(t: ExploreTable, words: string[]): string[] | null {
  const why: string[] = [];
  for (const w of words) {
    if (t.name.toLowerCase().includes(w)) continue;
    const col = t.columns.find((c) => c.name.toLowerCase().includes(w));
    if (col) { why.push(`column ${col.name}`); continue; }
    const tag = t.tags.find((x) => x.toLowerCase().includes(w));
    if (tag) { why.push(`tag ${tag}`); continue; }
    if (t.notes.some((n) => n.toLowerCase().includes(w))) { why.push("note"); continue; }
    return null;
  }
  return why;
}

const SHOWN = 300; // a search that matches everything still renders a bounded list

/** Namespaces, then tables (expand one to see its columns), with a search box over table, column, tag and note. */
export function Tree({ data, selected, go, onPickColumn, onPickTable }: {
  data: Explore;
  selected: string | null;
  go: (to: string) => void;
  onPickColumn?: (table: string, column: string) => void;
  /** In the SQL editor a table name is inserted into the query instead of opening the table's page. */
  onPickTable?: (table: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<Set<string>>(() => new Set(selected ? [selected.split(".")[0]] : []));
  const [cols, setCols] = useState<Set<string>>(new Set());
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const view = useMemo(() => {
    let total = 0;
    const spaces = data.namespaces
      .map((ns) => {
        const hits = ns.tables.flatMap((t) => {
          const why = words.length ? matchTable(t, words) : [];
          return why ? [{ t, why }] : [];
        });
        total += hits.length;
        return { name: ns.name, count: ns.tables.length, hits };
      })
      .filter((ns) => !words.length || ns.hits.length > 0);
    return { spaces, total };
  }, [data, query]); // eslint-disable-line react-hooks/exhaustive-deps
  const toggle = (set: Set<string>, key: string) => {
    const next = new Set(set);
    next.has(key) ? next.delete(key) : next.add(key);
    return next;
  };
  let budget = SHOWN;
  const tableCount = data.namespaces.reduce((n, ns) => n + ns.tables.length, 0);
  return (
    <div className="tree">
      <label htmlFor="tree-search" className="sr-only">Search tables, columns, tags and notes</label>
      <input id="tree-search" type="search" placeholder="Search tables, columns, tags, notes" value={query} onChange={(e) => setQuery(e.target.value)} />
      <p className="muted small" role="status">
        {words.length ? `${view.total} of ${tableCount} tables match` : `${tableCount} tables in ${data.namespaces.length} namespace${data.namespaces.length === 1 ? "" : "s"}`}
      </p>
      <ul role="tree" aria-label="Namespaces">
        {view.spaces.map((ns) => {
          const expanded = words.length > 0 || open.has(ns.name);
          const rows = words.length ? ns.hits : data.namespaces.find((x) => x.name === ns.name)!.tables.map((t) => ({ t, why: [] as string[] }));
          return (
            <li key={ns.name} role="treeitem" aria-expanded={expanded}>
              <button className="tree-ns" aria-label={`${ns.name}, ${words.length ? ns.hits.length : ns.count} tables`} onClick={() => setOpen(toggle(open, ns.name))}>
                <span aria-hidden>{expanded ? "▾" : "▸"}</span> <strong>{ns.name}</strong>
                <span className="muted small"> {words.length ? ns.hits.length : ns.count}</span>
              </button>
              {expanded && (
                <ul role="group">
                  {rows.map(({ t, why }) => {
                    if (budget <= 0) return null;
                    budget--;
                    const showCols = cols.has(t.name);
                    return (
                      <li key={t.name} role="treeitem" aria-expanded={showCols}>
                        <span className="tree-table">
                          <button className="ghost small" aria-label={`${showCols ? "Hide" : "Show"} columns of ${t.name}`} onClick={() => setCols(toggle(cols, t.name))}>
                            {showCols ? "▾" : "▸"}
                          </button>
                          {onPickTable ? (
                            <button className="ghost small" aria-label={`Insert ${t.name}`} onClick={() => onPickTable(t.name)}>
                              {t.table}
                            </button>
                          ) : (
                            <a
                              href={`/tables/${t.name}`}
                              aria-current={t.name === selected ? "page" : undefined}
                              onClick={(e) => { e.preventDefault(); go(`/tables/${t.name}`); }}
                            >
                              {t.table}
                            </a>
                          )}
                          <span className="muted small"> {t.rows.toLocaleString()} rows</span>
                          {why.length > 0 && <span className="muted small"> · matches {[...new Set(why)].join(", ")}</span>}
                        </span>
                        {showCols && (
                          <ul role="group" className="tree-cols">
                            {t.columns.map((c) => (
                              <li key={c.name} role="treeitem" aria-selected={false}>
                                {onPickColumn ? (
                                  <button className="ghost small" aria-label={`Insert ${t.name}.${c.name}`} onClick={() => onPickColumn(t.name, c.name)}>{c.name}</button>
                                ) : (
                                  <span>{c.name}</span>
                                )}
                                <span className="muted small"> {c.type}</span>
                              </li>
                            ))}
                          </ul>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </li>
          );
        })}
      </ul>
      {words.length > 0 && view.total > SHOWN && <p className="muted small">Showing the first {SHOWN}; narrow the search.</p>}
      {words.length > 0 && view.total === 0 && <p className="muted">No table matches “{query}”.</p>}
    </div>
  );
}
