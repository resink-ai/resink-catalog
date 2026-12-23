import { useEffect, useState } from "react";
import { api, type Overview, type Source } from "./api";
import { attention } from "./attention";
import { attentionText } from "./Health";
import { Badge, ErrorNote } from "./components";
import { bytes, fileName } from "./format";

const PROBLEM_TONE: Record<string, "bad" | "warn"> = { error: "bad", missing: "bad" };

/** Where a waiting file's question is answered. */
export const questionLink = (id: number) => `/data/folders?source=${id}`;

/** The first page: what is here, what needs attention (the same count as the sidebar, waiting files first), and what happened lately. */
export function Home({ go }: { go: (to: string) => void }) {
  const [ov, setOv] = useState<Overview | null>(null);
  const [waiting, setWaiting] = useState<Source[]>([]);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.overview().then(setOv).catch((e) => setError(e.message));
    api.questions().then(setWaiting).catch(() => setWaiting([]));
  }, []);
  const link = (to: string, label: React.ReactNode, aria?: string) => (
    <a href={to} aria-label={aria} onClick={(e) => { e.preventDefault(); go(to); }}>
      {label}
    </a>
  );
  if (error) return <ErrorNote error={error} />;
  if (!ov) return <p className="muted">Loading…</p>;
  const c = ov.counts;
  const todo = attention(ov, waiting);
  const stat = (label: string, value: string) => (
    <div className="stat">
      <span className="stat-value">{value}</span>
      <span className="muted">{label}</span>
    </div>
  );
  const when = (at: string) => new Date(at).toLocaleString();
  return (
    <div>
      <h2>Home</h2>
      <div className="stats" aria-label="Counts">
        {stat(c.namespaces === 1 ? "folder" : "folders", c.namespaces.toLocaleString())}
        {stat(c.tables === 1 ? "data set" : "data sets", c.tables.toLocaleString())}
        {stat(c.rows === 1 ? "row" : "rows", c.rows.toLocaleString())}
        {stat("on disk", bytes(c.size_bytes))}
      </div>
      {c.tables === 0 && (
        <p className="muted">
          Nothing here yet. {link("/data/folders", "Add a folder")} of CSV, Parquet or SQLite files to get started.
        </p>
      )}

      <section aria-label="Problems to act on">
        <h3>{todo.count === 0 ? "Needs attention" : attentionText(todo.count)}</h3>
        {todo.count === 0 ? (
          <p>
            <Badge tone="ok">All clear</Badge> <span className="muted">Nothing needs your attention.</span>
          </p>
        ) : (
          <ul className="problems">
            {todo.waiting.length > 0 && (
              <li>
                <Badge tone="warn">{todo.waiting.length}</Badge> <strong>{todo.waiting.length === 1 ? "File waiting for your answer" : "Files waiting for your answer"}</strong>
                <ul aria-label="Files waiting for your answer">
                  {todo.waiting.map((w) => (
                    <li key={w.id} className="small">
                      <code>{fileName(w.path)}</code>
                      {w.member ? ` (${w.member})` : ""} {link(questionLink(w.id), "Answer the question", `Answer the question about ${fileName(w.path)}`)}
                    </li>
                  ))}
                </ul>
              </li>
            )}
            {todo.problems.map((p) => (
              <li key={p.kind}>
                <Badge tone={PROBLEM_TONE[p.kind] ?? "warn"}>{p.count}</Badge> <strong>{p.title}</strong> {link(p.link, "Fix in Folders")}
                <ul>
                  {p.items.map((i) => (
                    <li key={i.id} className="small">
                      {link(`/data/folders?source=${i.id}`, <code>{fileName(i.path)}</code>, `Open ${fileName(i.path)} in Folders`)}
                      {i.member ? ` (${i.member})` : ""} <span className="muted">{i.why ?? ""}</span>
                    </li>
                  ))}
                  {p.count > p.items.length && <li className="muted small">and {p.count - p.items.length} more</li>}
                </ul>
              </li>
            ))}
          </ul>
        )}
      </section>

      <div className="two">
        <section aria-label="Recent imports">
          <h3>Recent imports</h3>
          {ov.recent_imports.length === 0 ? (
            <p className="muted">No imports yet.</p>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th scope="col">Data set</th>
                    <th scope="col" className="num">Rows</th>
                    <th scope="col">Imported</th>
                  </tr>
                </thead>
                <tbody>
                  {ov.recent_imports.map((r, i) => (
                    <tr key={i}>
                      <td>{link(`/data/${r.table}`, r.table)}</td>
                      <td className="num">{r.rows === null ? "?" : r.rows.toLocaleString()}</td>
                      <td>{when(r.at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
        <section aria-label="Recent pushes">
          <h3>Recent pushes</h3>
          {ov.recent_pushes.length === 0 ? (
            <p className="muted">Nothing pushed yet.</p>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th scope="col">Data set</th>
                    <th scope="col">To</th>
                    <th scope="col">Pushed</th>
                  </tr>
                </thead>
                <tbody>
                  {ov.recent_pushes.map((r, i) => (
                    <tr key={i}>
                      <td>{link(`/data/${r.table}`, r.table)}</td>
                      <td>{r.target}</td>
                      <td>{when(r.at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
