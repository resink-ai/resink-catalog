import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type Explore, type QueryResult } from "./api";
import { DataTable, ErrorNote } from "./components";
import { Editor, type EditorHandle } from "./Editor";
import { addHistory, clearHistory, ident, loadHistory, loadTabs, newTab, qualified, saveTabs, type HistoryItem, type Tab } from "./sqlStore";
import { Tree } from "./Tree";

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
    const wanted = new URLSearchParams(search).get("table");
    if (wanted) {
      const s = starter(wanted);
      const t = newTab(saved.tabs.length + 1, s.sql, s.namespace, wanted);
      return { tabs: [...saved.tabs, t], active: t.id };
    }
    return saved;
  });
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
  const [running, setRunning] = useState(false);
  const [took, setTook] = useState<number | null>(null);
  const [history, setHistory] = useState<HistoryItem[]>(loadHistory);
  const [showHistory, setShowHistory] = useState(false);
  const current = useRef<{ id: string; abort: AbortController } | null>(null);

  const run = useCallback(async () => {
    const text = (editor.current?.runText() ?? tab.sql).trim();
    if (!text || current.current) return;
    const id = Math.random().toString(36).slice(2);
    const abort = new AbortController();
    current.current = { id, abort };
    setRunning(true);
    setError(null);
    const t0 = performance.now();
    let item: HistoryItem;
    try {
      const r = await api.query(text, tab.namespace || undefined, { queryId: id, signal: abort.signal });
      setResult(r);
      item = { sql: text, namespace: tab.namespace, at: Date.now(), ms: Math.round(performance.now() - t0), rows: r.rows.length, error: null };
    } catch (e) {
      const cancelled = abort.signal.aborted || /cancelled/.test((e as Error).message);
      setResult(null);
      setError(cancelled ? "Query cancelled." : (e as Error).message);
      item = { sql: text, namespace: tab.namespace, at: Date.now(), ms: Math.round(performance.now() - t0), rows: null, error: cancelled ? "cancelled" : (e as Error).message };
    } finally {
      current.current = null;
      setRunning(false);
    }
    setTook(item.ms);
    setHistory(addHistory(item));
  }, [tab.sql, tab.namespace]);

  const cancel = () => {
    const c = current.current;
    if (!c) return;
    c.abort.abort(); // stop waiting at once ...
    void api.cancelQuery(c.id).catch(() => {}); // ... and stop the work on the server
  };

  const [csvError, setCsvError] = useState<string | null>(null);
  const csv = async () => {
    setCsvError(null);
    try {
      const text = (editor.current?.runText() ?? tab.sql).trim();
      const { blob } = await api.queryCsv(text, tab.namespace || undefined);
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
  };
  const load = (h: HistoryItem) => {
    patch({ sql: h.sql, namespace: h.namespace });
    setShowHistory(false);
  };

  return (
    <div className="sql-page">
      <aside className="sql-schema" aria-label="Schema browser">
        <h3>Schema</h3>
        {explore && explore.namespaces.length > 0 ? (
          <Tree
            data={explore}
            selected={null}
            go={go}
            onPickTable={(t) => editor.current?.insert(tab.namespace && t.startsWith(tab.namespace + ".") ? ident(t.slice(tab.namespace.length + 1)) : qualified(t))}
            onPickColumn={(_, c) => editor.current?.insert(ident(c))}
          />
        ) : (
          <p className="muted small">{explore ? "No tables yet." : "Loading…"}</p>
        )}
      </aside>
      <div className="sql-main">
        <h2>SQL</h2>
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
          Read-only. Tables are <code>namespace.table</code>, or by name alone in the default namespace. Ctrl+Enter runs the selected text, or
          the whole query.
        </p>
        <div className="row">
          {namespaces.length > 0 && (
            <>
              <label htmlFor="default-namespace">Default namespace</label>
              <select id="default-namespace" value={tab.namespace} onChange={(e) => patch({ namespace: e.target.value })}>
                <option value="">none (main, or a name used only once)</option>
                {namespaces.map((ns) => (
                  <option key={ns} value={ns}>
                    {ns}
                  </option>
                ))}
              </select>
            </>
          )}
        </div>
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
          <button className="ghost" onClick={() => setShowHistory(!showHistory)} aria-expanded={showHistory}>
            History ({history.length})
          </button>
          {running && <span role="status" className="muted">Running…</span>}
          {!running && result && (
            <span role="status" className="muted">
              {result.rows.length} row{result.rows.length === 1 ? "" : "s"}
              {result.truncated ? " (more rows exist; Download CSV has them all)" : ""}
              {took !== null ? ` · ${took < 1000 ? `${took} ms` : `${(took / 1000).toFixed(2)} s`}` : ""}
            </span>
          )}
        </div>
        <ErrorNote error={error ?? csvError} />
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
                    {new Date(h.at).toLocaleString()} · {h.ms} ms · {h.error ? h.error : `${h.rows} rows`}
                  </span>
                </li>
              ))}
            </ul>
          </section>
        )}
        {result && <DataTable caption="Query result" columns={result.columns} rows={result.rows} />}
      </div>
    </div>
  );
}
