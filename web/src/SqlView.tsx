import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, type Explore, type QueryResult, type SavedQuery } from "./api";
import { Chart } from "./Chart";
import { plural } from "./format";
import { DataTable, EMPTY_TABLE, ErrorNote, NotCompleteLine } from "./components";
import { Editor, type EditorHandle } from "./Editor";
import { addHistory, clearHistory, ident, loadHistory, loadTabs, newTab, qualified, saveTabs, type HistoryItem, type Tab } from "./sqlStore";
import { groupSaved, starters } from "./starters";
import { Tree } from "./Tree";

/** Line and column (both from 1) of `offset` in `text`, and that line, for pointing at a problem. */
export function lineAt(text: string, offset: number): { line: number; column: number; text: string } {
  const before = text.slice(0, offset);
  const start = before.lastIndexOf("\n") + 1;
  const end = text.indexOf("\n", offset);
  return { line: before.split("\n").length, column: offset - start + 1, text: text.slice(start, end < 0 ? undefined : end) };
}

/** Every part is quoted so unusual names still parse. */
export const quoted = (name: string) => name.split(".").map((p) => `"${p.replace(/"/g, '""')}"`).join(".");

/** `/sql?table=ns.t`: the namespace chosen and a starter query for that table. */
export function starter(table: string): { namespace: string; sql: string } {
  const [ns, ...rest] = table.split(".");
  return { namespace: ns, sql: `select * from ${ident(rest.join("."))} limit 100` };
}

export function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function SqlView({ search = "", go = () => {} }: { search?: string; go?: (to: string) => void }) {
  const [state, setState] = useState(() => {
    const saved = loadTabs();
    const params = new URLSearchParams(search);
    const given = params.get("sql"); // a query another page ran (the sample's steps): open it as it ran
    if (given) {
      const title = params.get("title") || "Query";
      const asOf = params.get("table") && /^\d+$/.test(params.get("snapshot") ?? "") ? { [params.get("table")!]: params.get("snapshot")! } : undefined;
      const same = saved.tabs.find((t) => t.title === title && t.sql === given && JSON.stringify(t.asOf ?? {}) === JSON.stringify(asOf ?? {}));
      if (same) return { tabs: saved.tabs, active: same.id };
      const t = newTab(saved.tabs.length + 1, given, "", title);
      if (asOf) t.asOf = asOf;
      return { tabs: [...saved.tabs, t], active: t.id };
    }
    const wanted = params.get("table");
    if (wanted) {
      const s = starter(wanted);
      const snap = params.get("snapshot") ?? "";
      const title = /^\d+$/.test(snap) ? `${wanted} (earlier version)` : wanted;
      // the same link again (a reload, a second click) goes to the tab it made, not to a new one
      const version = /^\d+$/.test(snap) ? snap : "";
      const same = saved.tabs.find((t) => t.title === title && t.sql === s.sql && t.namespace === s.namespace && (t.asOf?.[wanted] ?? "") === version);
      if (same) return { tabs: saved.tabs, active: same.id };
      const t = newTab(saved.tabs.length + 1, s.sql, s.namespace, title);
      if (/^\d+$/.test(snap)) t.asOf = { [wanted]: snap };
      return { tabs: [...saved.tabs, t], active: t.id };
    }
    return saved;
  });
  // the link has done its work: take it out of the address bar, so a reload does not open it again
  useEffect(() => {
    if (search) window.history.replaceState(null, "", location.pathname);
  }, [search]);
  const { tabs, active } = state;
  const tab = tabs.find((t) => t.id === active) ?? tabs[0];
  const patch = (p: Partial<Tab>) => setState((s) => ({ ...s, tabs: s.tabs.map((t) => (t.id === tab.id ? { ...t, ...p } : t)) }));
  useEffect(() => saveTabs(tabs, active), [tabs, active]);

  const [explore, setExplore] = useState<Explore | null>(null);
  useEffect(() => {
    api.explore().then(setExplore).catch(() => setExplore({ namespaces: [] }));
  }, []);
  const schema = useMemo(() => {
    const out: Record<string, string[]> = {};
    for (const ns of explore?.namespaces ?? []) for (const t of ns.tables) out[t.name] = t.columns.map((c) => c.name);
    return out;
  }, [explore]);
  const namespaces = (explore?.namespaces ?? []).map((n) => n.name);

  const editor = useRef<EditorHandle>(null);
  const [result, setResult] = useState<QueryResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [errorAt, setErrorAt] = useState<number | null>(null); // where in the tab's SQL the last error is
  const [errorDetails, setErrorDetails] = useState<string | null>(null); // the engine's own words for it
  const [running, setRunning] = useState(false);
  const [took, setTook] = useState<number | null>(null);
  const [history, setHistory] = useState<HistoryItem[]>(loadHistory);
  const [showHistory, setShowHistory] = useState(false);
  const current = useRef<{ id: string; abort: AbortController } | null>(null);

  const run = useCallback(async () => {
    const whole = editor.current?.runText() ?? tab.sql;
    const text = whole.trim();
    if (!text || current.current) return;
    const start = (editor.current?.runStart() ?? 0) + (whole.length - whole.trimStart().length); // the engine counts from `text`
    const id = Math.random().toString(36).slice(2);
    const abort = new AbortController();
    current.current = { id, abort };
    setRunning(true);
    setError(null);
    setErrorAt(null);
    setErrorDetails(null);
    const t0 = performance.now();
    let item: HistoryItem;
    try {
      const r = await api.query(text, tab.namespace || undefined, { queryId: id, signal: abort.signal, asOf: tab.asOf });
      setResult(r);
      item = { sql: text, namespace: tab.namespace, at: Date.now(), ms: Math.round(performance.now() - t0), rows: r.rows.length, error: null };
    } catch (e) {
      const cancelled = abort.signal.aborted || /cancelled/.test((e as Error).message);
      setResult(null);
      setError(cancelled ? "Query cancelled." : (e as Error).message);
      if (!cancelled && e instanceof ApiError && e.position !== null) setErrorAt(start + e.position);
      if (!cancelled && e instanceof ApiError) setErrorDetails(e.details);
      item = { sql: text, namespace: tab.namespace, at: Date.now(), ms: Math.round(performance.now() - t0), rows: null, error: cancelled ? "cancelled" : (e as Error).message };
    } finally {
      current.current = null;
      setRunning(false);
    }
    setTook(item.ms);
    setHistory(addHistory(item));
  }, [tab.sql, tab.namespace, tab.asOf]);

  const cancel = () => {
    const c = current.current;
    if (!c) return;
    c.abort.abort(); // stop waiting at once ...
    void api.cancelQuery(c.id).catch(() => {}); // ... and stop the work on the server
  };

  const [saved, setSaved] = useState<SavedQuery[]>([]);
  const [showSaved, setShowSaved] = useState(false);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [saveName, setSaveName] = useState("");
  const [saveError, setSaveError] = useState<string | null>(null);
  const [exists, setExists] = useState(false);
  const [savedNote, setSavedNote] = useState<string | null>(null);
  const [showChart, setShowChart] = useState(false);
  const loadSaved = () => api.savedQueries().then(setSaved).catch(() => {});
  useEffect(() => void loadSaved(), []);
  const save = async (overwrite = false) => {
    setSaveError(null);
    try {
      await api.saveQuery(saveName, (editor.current?.runText() ?? tab.sql).trim() || tab.sql, tab.namespace, overwrite);
      setExists(false);
      setSavedNote(tab.asOf ? `Saved "${saveName.trim()}" without the earlier version: opened later it reads the current data.` : null);
      patch({ title: saveName.trim() });
      setSaveName("");
      await loadSaved();
    } catch (e) {
      setSaveError((e as Error).message);
      setExists(/exists already/.test((e as Error).message));
    }
  };
  const openSaved = (q: SavedQuery) => {
    const t = newTab(tabs.length + 1, q.sql, q.namespace, q.name);
    setState({ tabs: [...tabs, t], active: t.id });
    setResult(null);
    setError(null);
    setErrorAt(null);
    setErrorDetails(null);
  };
  const pickStarter = (sql: string, namespace: string, title: string) => {
    if (tab.sql.trim()) {
      const t = newTab(tabs.length + 1, sql, namespace, title);
      setState({ tabs: [...tabs, t], active: t.id });
    } else patch({ sql, namespace, title });
    setResult(null);
    setError(null);
    setErrorAt(null);
    setErrorDetails(null);
  };
  const [csvError, setCsvError] = useState<string | null>(null);
  const csv = async () => {
    setCsvError(null);
    try {
      const text = (editor.current?.runText() ?? tab.sql).trim();
      const { blob } = await api.queryCsv(text, tab.namespace || undefined, tab.asOf);
      download(blob, "result.csv");
    } catch (e) {
      setCsvError((e as Error).message);
    }
  };

  const add = () => {
    const t = newTab(tabs.length + 1, "", tab.namespace);
    setState({ tabs: [...tabs, t], active: t.id });
    setResult(null);
    setError(null);
    setErrorAt(null);
    setErrorDetails(null);
  };
  const close = (id: string) => {
    if (tabs.length === 1) return patch({ sql: "" });
    const rest = tabs.filter((t) => t.id !== id);
    setState({ tabs: rest, active: id === active ? rest[0].id : active });
  };
  const choose = (id: string) => {
    setState({ tabs, active: id });
    setResult(null);
    setError(null);
    setErrorAt(null);
    setErrorDetails(null);
  };
  const groups = groupSaved(saved, namespaces);
  const suggestions = tab.sql.trim() ? [] : starters(explore);
  const place = errorAt !== null && errorAt <= tab.sql.length ? lineAt(tab.sql, errorAt) : null;
  const load = (h: HistoryItem) => {
    patch({ sql: h.sql, namespace: h.namespace });
    setShowHistory(false);
  };

  return (
    <div className="sql-page">
      <aside className="sql-schema" aria-label="Data sets and columns">
        <h3>Data sets</h3>
        {explore && explore.namespaces.length > 0 ? (
          <Tree
            data={explore}
            selected={null}
            go={go}
            onPickTable={(t) => editor.current?.insert(tab.namespace && t.startsWith(tab.namespace + ".") ? ident(t.slice(tab.namespace.length + 1)) : qualified(t))}
            onPickColumn={(_, c) => editor.current?.insert(ident(c))}
          />
        ) : (
          <p className="muted small">{explore ? "No data yet." : "Loading…"}</p>
        )}
        <section aria-label="Saved queries" className="saved-list">
          <h3>Saved queries</h3>
          {saved.length === 0 && <p className="muted small">Nothing saved yet. Write a query, then Save it to find it here.</p>}
          {groups.map((g) => (
            <div key={g.folder ?? ""} role="group" aria-label={g.folder ? `About ${g.folder}` : "Other saved queries"}>
              <h4>{g.folder ? `About ${g.folder}` : "Other"}</h4>
              <ul>
                {g.queries.map((q) => (
                  <li key={q.id}>
                    {deleting === q.id ? (
                      <span className="row small">
                        Delete “{q.name}”?
                        <button className="danger small" onClick={() => void api.deleteQuery(q.id).then(loadSaved).catch((e) => setError(e.message)).finally(() => setDeleting(null))}>
                          Delete
                        </button>
                        <button className="ghost small" onClick={() => setDeleting(null)}>
                          Keep
                        </button>
                      </span>
                    ) : (
                      <>
                        <button className="ghost saved-open" onClick={() => openSaved(q)} aria-label={`Open saved query ${q.name}`} title={q.sql}>
                          {q.name}
                        </button>
                        <button className="ghost small" aria-label={`Delete saved query ${q.name}`} onClick={() => setDeleting(q.id)}>
                          ×
                        </button>
                      </>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </section>
      </aside>
      <div className="sql-main">
        <h2>Queries</h2>
        <div role="tablist" aria-label="Queries" className="tabs sql-tabs">
          {tabs.map((t) => (
            <span key={t.id} className="sql-tab">
              <button role="tab" aria-selected={t.id === tab.id} onClick={() => choose(t.id)}>
                {t.title}
              </button>
              <button className="ghost small" aria-label={`Close ${t.title}`} onClick={() => close(t.id)}>
                ×
              </button>
            </span>
          ))}
          <button className="ghost" onClick={add} aria-label="New query tab">
            +
          </button>
        </div>
        <p className="muted small">
          Read-only: a query never changes your data. Write a data set as <code>folder.name</code>, or by its name alone in the folder
          chosen below. Ctrl+Enter runs the selected text, or the whole query.
        </p>
        <div className="row">
          {namespaces.length > 0 && (
            <>
              <label htmlFor="default-namespace">Folder for names alone</label>
              <select id="default-namespace" value={tab.namespace} onChange={(e) => patch({ namespace: e.target.value })}>
                <option value="">none (main, or a name used in one folder only)</option>
                {namespaces.map((ns) => (
                  <option key={ns} value={ns}>
                    {ns}
                  </option>
                ))}
              </select>
            </>
          )}
        </div>
        {suggestions.length > 0 && (
          <section aria-label="Start with" className="starters">
            <span className="muted small">Start with one of these, made from your data:</span>
            {suggestions.map((q) => (
              <button key={q.title} onClick={() => pickStarter(q.sql, q.namespace, q.title)}>
                {q.title}
              </button>
            ))}
          </section>
        )}
        <Editor ref={editor} value={tab.sql} onChange={(sql) => patch({ sql })} onRun={() => void run()} schema={schema} defaultSchema={tab.namespace || undefined} />
        <div className="row">
          <button className="primary" onClick={() => void run()} disabled={running || !tab.sql.trim()}>
            Run
          </button>
          <button onClick={cancel} disabled={!running}>
            Cancel
          </button>
          <button onClick={() => void csv()} disabled={running || !tab.sql.trim()}>
            Download CSV
          </button>
          <button className="ghost" onClick={() => setShowSaved(!showSaved)} aria-expanded={showSaved}>
            Save…
          </button>
          <button className="ghost" onClick={() => setShowHistory(!showHistory)} aria-expanded={showHistory}>
            History ({history.length})
          </button>
          {running && <span role="status" className="muted">Running…</span>}
          {!running && result && (
            <span role="status" className="muted">
              {plural(result.rows.length, "row")}
              {result.truncated ? " (more rows exist; Download CSV has them all)" : ""}
              {took !== null ? ` · ${took < 1000 ? `${took} ms` : `${(took / 1000).toFixed(2)} s`}` : ""}
            </span>
          )}
        </div>
        {tab.asOf && (
          <p role="note" className="asof">
            Reading {Object.keys(tab.asOf).map((t) => `an earlier version of ${t}`).join(", ")}, not the current data.{" "}
            <button className="ghost small" onClick={() => patch({ asOf: undefined, title: tab.title.replace(/ @ \d+$| \(earlier version\)$/, "") })}>
              Use current data
            </button>
          </p>
        )}
        <ErrorNote error={error ?? csvError} />
        {error && place && (
          <div className="sql-place" aria-label="Where the problem is">
            <p className="small">
              Line {place.line}, column {place.column}:{" "}
              <button className="ghost small" onClick={() => editor.current?.select(errorAt!)}>
                Show in the query
              </button>
            </p>
            <pre aria-hidden="true">
              {place.text}
              {"\n"}
              {" ".repeat(Math.max(place.column - 1, 0))}^
            </pre>
          </div>
        )}
        {error && errorDetails && (
          <details className="error-details">
            <summary>Details</summary>
            <pre>{errorDetails}</pre>
          </details>
        )}
        {showSaved && (
          <section aria-label="Saved queries" className="history">
            <form className="row" onSubmit={(e) => { e.preventDefault(); void save(false); }}>
              <label htmlFor="save-name">Save this query as</label>
              <input id="save-name" value={saveName} onChange={(e) => { setSaveName(e.target.value); setExists(false); }} />
              <button type="submit" disabled={!saveName.trim() || !tab.sql.trim()}>Save</button>
              {exists && <button type="button" className="danger" onClick={() => void save(true)}>Replace the saved one</button>}
            </form>
            {tab.asOf && (
              <p role="note" className="muted small">
                This tab reads an earlier version. A saved query keeps only the SQL, so opened later it reads the current data.
              </p>
            )}
            {savedNote && <p role="status" className="small">{savedNote}</p>}
            <ErrorNote error={saveError} />
          </section>
        )}
        {showHistory && (
          <section aria-label="Query history" className="history">
            <div className="row between">
              <strong>History (kept in this browser)</strong>
              <button className="ghost small" onClick={() => { clearHistory(); setHistory([]); }}>
                Clear
              </button>
            </div>
            {history.length === 0 && <p className="muted small">Nothing run yet.</p>}
            <ul>
              {history.map((h) => (
                <li key={`${h.at}-${h.sql}`}>
                  <button className="ghost" onClick={() => load(h)} aria-label={`Open: ${h.sql.slice(0, 60)}`}>
                    <code>{h.sql.replace(/\s+/g, " ").slice(0, 100)}</code>
                  </button>
                  <span className="muted small">
                    {" "}
                    {new Date(h.at).toLocaleString()} · {h.ms} ms · {h.error ? h.error : plural(h.rows ?? 0, "row")}
                  </span>
                </li>
              ))}
            </ul>
          </section>
        )}
        {result && result.rows.length > 0 && (
          <button className="ghost" onClick={() => setShowChart(!showChart)} aria-expanded={showChart}>
            {showChart ? "Hide chart" : "Chart this result"}
          </button>
        )}
        {result && showChart && result.rows.length > 0 && <Chart result={result} />}
        {result && <NotCompleteLine nc={result.not_complete} go={go} />}
        {result && (
          <DataTable
            caption="Query result"
            columns={result.columns}
            types={result.types}
            rows={result.rows}
            empty={emptyWords(result.empty_tables ?? [])}
          />
        )}
      </div>
    </div>
  );
}

/** No row from a data set with rows is a filter without a hit; from an empty data set it is that data set's state. */
export function emptyWords(empty: string[]): string {
  if (empty.length === 0) return "No row matches.";
  if (empty.length === 1) return EMPTY_TABLE.replace("This data set", empty[0]);
  return `${empty.join(", ")} have no rows. Their files had only column names.`;
}
