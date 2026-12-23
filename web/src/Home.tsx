import { useEffect, useState } from "react";
import { api, type Overview } from "./api";
import { Badge, ErrorNote } from "./components";
import { bytes, fileName, plural } from "./format";

const PROBLEM_TONE: Record<string, "bad" | "warn" | "plain"> = { error: "bad", missing: "bad", clash: "warn", skipped: "plain", dropped: "plain", changed: "warn" };

/** The first page: what is here, what happened lately, and what needs attention, each with where to fix it. */
export function Home({ go }: { go: (to: string) => void }) {
  const [ov, setOv] = useState<Overview | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.overview().then(setOv).catch((e) => setError(e.message));
  }, []);
  const link = (to: string, label: string) => (
    <a href={to} onClick={(e) => { e.preventDefault(); go(to); }}>
      {label}
    </a>
  );
  if (error) return <ErrorNote error={error} />;
  if (!ov) return <p className="muted">Loading…</p>;
  const c = ov.counts;
  const stat = (label: string, value: string) => (
    <div className="stat">
      <span className="stat-value">{value}</span>
      <span className="muted">{label}</span>
    </div>
  );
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
        <h3>Needs attention</h3>
        {ov.problems.length === 0 ? (
          <p>
            <Badge tone="ok">All clear</Badge> <span className="muted">Nothing needs your attention.</span>
          </p>
        ) : (
          <ul className="problems">
            {ov.problems.map((p) => (
              <li key={p.kind}>
                <Badge tone={PROBLEM_TONE[p.kind] ?? "warn"}>{p.count}</Badge> <strong>{p.title}</strong> {link(p.link, "Fix in Folders")}
                <ul>
                  {p.items.map((i) => (
                    <li key={i.id} className="small">
                      <a href={`/data/folders?source=${i.id}`} onClick={(e) => { e.preventDefault(); go(`/data/folders?source=${i.id}`); }} aria-label={`Open ${fileName(i.path)} in Folders`}>
                        <code>{fileName(i.path)}</code>
                      </a>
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
          {ov.recent_imports.length === 0 && <p className="muted">No imports yet.</p>}
          <ul>
            {ov.recent_imports.map((r, i) => (
              <li key={i}>
                {link(`/data/${r.table}`, r.table)} <span className="muted small">{r.rows === null ? "? rows" : plural(r.rows, "row")} · {new Date(r.at).toLocaleString()}</span>
              </li>
            ))}
          </ul>
        </section>
        <section aria-label="Recent pushes">
          <h3>Recent pushes</h3>
          {ov.recent_pushes.length === 0 && <p className="muted">Nothing pushed yet.</p>}
          <ul>
            {ov.recent_pushes.map((r, i) => (
              <li key={i}>
                {link(`/data/${r.table}`, r.table)} <span className="muted small">to {r.target} · {new Date(r.at).toLocaleString()}</span>
              </li>
            ))}
          </ul>
        </section>
      </div>
    </div>
  );
}
