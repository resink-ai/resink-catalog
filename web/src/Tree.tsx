import { useEffect, useMemo, useState } from "react";
import type { Explore, ExploreTable } from "./api";
import { typeWords } from "./components";
import { plural } from "./format";

/** Why a data set matched the search, or null when it did not. Every word must match its name, a column or a note. Tags stay in the engine but are not searched or shown here. */
export function matchTable(t: ExploreTable, words: string[]): string[] | null {
  const why: string[] = [];
  for (const w of words) {
    if (t.name.toLowerCase().includes(w)) continue;
    const col = t.columns.find((c) => c.name.toLowerCase().includes(w));
    if (col) { why.push(`column ${col.name}`); continue; }
    if (t.notes.some((n) => n.toLowerCase().includes(w))) { why.push("note"); continue; }
    return null;
  }
  return why;
}

/** Every expanded namespace shows its tables, up to this many; a namespace with more says how many it left out. */
export const PER_NAMESPACE = 200;

/** Folders, then data sets (expand one to see its columns), with a search box over name, column and note. */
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
  // the open data set's folder opens when the data set changes (a link, the back button), and the item scrolls into view
  useEffect(() => {
    if (!selected) return;
    setOpen((o) => (o.has(selected.split(".")[0]) ? o : new Set([...o, selected.split(".")[0]])));
    const t = setTimeout(() => document.querySelector<HTMLElement>('.tree a[aria-current="page"]')?.scrollIntoView?.({ block: "nearest" }), 0);
    return () => clearTimeout(t);
  }, [selected]);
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
  const tableCount = data.namespaces.reduce((n, ns) => n + ns.tables.length, 0);
  return (
    <div className="tree">
      <label htmlFor="tree-search" className="sr-only">Search data sets, columns and notes</label>
      <input id="tree-search" type="search" placeholder="Search data sets, columns, notes" value={query} onChange={(e) => setQuery(e.target.value)} />
      <p className="muted small" role="status">
        {words.length ? `${view.total.toLocaleString()} of ${plural(tableCount, "data set")} match` : `${plural(tableCount, "data set")} in ${plural(data.namespaces.length, "folder")}`}
      </p>
      <ul role="tree" aria-label="Folders">
        {view.spaces.map((ns) => {
          const expanded = words.length > 0 || open.has(ns.name);
          const rows = words.length ? ns.hits : data.namespaces.find((x) => x.name === ns.name)!.tables.map((t) => ({ t, why: [] as string[] }));
          return (
            <li key={ns.name} role="treeitem" aria-expanded={expanded}>
              <button className="tree-ns" aria-expanded={expanded} aria-label={`${ns.name}, ${plural(words.length ? ns.hits.length : ns.count, "data set")}`} onClick={() => setOpen(toggle(open, ns.name))}>
                <span aria-hidden>{expanded ? "▾" : "▸"}</span> <strong>{ns.name}</strong>
                <span className="muted small"> {words.length ? ns.hits.length : ns.count}</span>
              </button>
              {expanded && (
                <ul role="group">
                  {rows.slice(0, PER_NAMESPACE).map(({ t, why }) => {
                    const showCols = cols.has(t.name);
                    return (
                      <li key={t.name} role="treeitem" aria-expanded={showCols}>
                        <span className="tree-table">
                          <button className="ghost small" aria-expanded={showCols} aria-label={`${showCols ? "Hide" : "Show"} columns of ${t.name}`} onClick={() => setCols(toggle(cols, t.name))}>
                            {showCols ? "▾" : "▸"}
                          </button>
                          {onPickTable ? (
                            <button className="ghost small" aria-label={`Insert ${t.name}`} onClick={() => onPickTable(t.name)}>
                              {t.table}
                            </button>
                          ) : (
                            <a
                              href={`/data/${t.name}`}
                              aria-current={t.name === selected ? "page" : undefined}
                              onClick={(e) => { e.preventDefault(); go(`/data/${t.name}`); }}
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
                                <span className="muted small"> {typeWords(c.type)}</span>
                              </li>
                            ))}
                          </ul>
                        )}
                      </li>
                    );
                  })}
                  {rows.length > PER_NAMESPACE && (
                    <li className="muted small" role="note">
                      Showing the first {PER_NAMESPACE} of {plural(rows.length, "data set")} in {ns.name}
                      {words.length ? "; narrow the search" : "; search to find the others"}.
                    </li>
                  )}
                </ul>
              )}
            </li>
          );
        })}
      </ul>
      {words.length > 0 && view.total === 0 && <p className="muted">No data set matches “{query}”.</p>}
    </div>
  );
}
