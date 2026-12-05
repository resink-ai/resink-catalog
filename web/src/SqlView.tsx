import { useEffect, useState } from "react";
import { api, type QueryResult } from "./api";
import { DataTable, ErrorNote } from "./components";

/** Every part is quoted so unusual names still parse. */
export const quoted = (name: string) => name.split(".").map((p) => `"${p.replace(/"/g, '""')}"`).join(".");

const NS_KEY = "resink-catalog.sql-namespace";
const remembered = () => {
  try {
    return sessionStorage.getItem(NS_KEY) ?? "";
  } catch {
    return "";
  }
};

/** `/sql?table=ns.t`: the namespace chosen and a starter query for that table. */
export function starter(table: string): { namespace: string; sql: string } {
  const [ns, ...rest] = table.split(".");
  return { namespace: ns, sql: `select * from ${quoted(rest.join("."))} limit 100` };
}

export function SqlView({ search = "" }: { search?: string }) {
  const wanted = new URLSearchParams(search).get("table");
  const first = wanted ? starter(wanted) : null;
  const [sql, setSql] = useState(first?.sql ?? "");
  const [tables, setTables] = useState<string[]>([]);
  const [namespace, setNamespace] = useState(first?.namespace ?? remembered());
  useEffect(() => {
    api.tables().then((t) => setTables(t.map((x) => x.name))).catch(() => setTables([]));
  }, []);
  const namespaces = [...new Set(tables.map((t) => t.split(".")[0]))].sort();
  const choose = (ns: string) => {
    setNamespace(ns);
    try {
      sessionStorage.setItem(NS_KEY, ns);
    } catch {
      /* a private window: the choice lasts until the page closes */
    }
  };
  // a table of the default namespace can be written without it
  const select = (t: string) => {
    const [ns, ...rest] = t.split(".");
    return namespace && ns === namespace ? `select * from ${quoted(rest.join("."))} limit 20` : `select * from ${quoted(t)} limit 20`;
  };
  const [result, setResult] = useState<QueryResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);

  const run = async () => {
    setRunning(true);
    setError(null);
    try {
      setResult(await api.query(sql, namespace || undefined));
    } catch (e) {
      setResult(null);
      setError((e as Error).message);
    } finally {
      setRunning(false);
    }
  };

  return (
    <div>
      <h2>SQL</h2>
      <p className="muted">
        Read-only. Refer to tables as <code>namespace.table</code>, or by name alone in the default namespace. Press Ctrl+Enter to
        run.
      </p>
      {namespaces.length > 0 && (
        <div className="row">
          <label htmlFor="default-namespace">Default namespace</label>
          <select id="default-namespace" value={namespace} onChange={(e) => choose(e.target.value)}>
            <option value="">none (main, or a name used only once)</option>
            {namespaces.map((ns) => (
              <option key={ns} value={ns}>
                {ns}
              </option>
            ))}
          </select>
        </div>
      )}
      {tables.length > 0 && (
        <div className="chips" aria-label="Tables">
          {tables.map((t) => (
            <button key={t} className="chip" onClick={() => setSql(select(t))}>
              {t}
            </button>
          ))}
        </div>
      )}
      <label htmlFor="sql" className="sr-only">
        SQL query
      </label>
      <textarea
        id="sql"
        value={sql}
        spellCheck={false}
        placeholder="select * from namespace.table limit 10"
        rows={6}
        onChange={(e) => setSql(e.target.value)}
        onKeyDown={(e) => {
          if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
            e.preventDefault();
            void run();
          }
        }}
      />
      <div className="row">
        <button className="primary" onClick={() => void run()} disabled={running || !sql.trim()}>
          Run
        </button>
        {result && (
          <span role="status" className="muted">
            {result.rows.length} row{result.rows.length === 1 ? "" : "s"}
            {result.truncated ? " (more rows exist; showing the first batch)" : ""}
          </span>
        )}
      </div>
      <ErrorNote error={error} />
      {result && <DataTable caption="Query result" columns={result.columns} rows={result.rows} />}
    </div>
  );
}
