import { useState } from "react";
import { api, type Diff, type Sample, type Snapshot } from "./api";
import { DataTable, ErrorNote } from "./components";
import { plural } from "./format";

/** What an import did, in words (the engine's operation names stay in the API). */
const DID: Record<string, string> = { append: "rows added", overwrite: "replaced", replace: "changed", delete: "rows removed" };

/** A replacement is one version (the engine lists no step between): "Replaced: 3 rows, now 4". */
export const did = (s: Snapshot) =>
  s.operation === "overwrite" ? `Replaced: ${plural(s.deleted_records, "row")}, now ${s.total_records.toLocaleString()}` : (DID[s.operation] ?? s.operation);

/** Every version, newest first, with the ways to look at an older one: its rows, a query of it, and what changed between two. */
export function Versions({ name, snapshots, go }: { name: string; snapshots: Snapshot[]; go?: (to: string) => void }) {
  const newest = [...snapshots].reverse();
  const [sample, setSample] = useState<{ id: string; data: Sample } | null>(null);
  const [pick, setPick] = useState<string[]>([]);
  const [diff, setDiff] = useState<Diff | null>(null);
  const [error, setError] = useState<string | null>(null);
  const guard = async (fn: () => Promise<void>) => {
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const toggle = (id: string) => {
    setDiff(null);
    setPick((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id].slice(-2)));
  };
  const number = (id: string) => snapshots.findIndex((s) => s.snapshot_id === id) + 1; // version 1 is the first import
  const [a, b] = pick.length === 2 ? [...pick].sort((x, y) => snapshots.findIndex((s) => s.snapshot_id === x) - snapshots.findIndex((s) => s.snapshot_id === y)) : ["", ""];
  return (
    <div>
      <ErrorNote error={error} />
      <div className="table-wrap">
        <table aria-label="Versions">
          <thead>
            <tr>
              <th scope="col">Compare</th>
              <th scope="col">Version</th>
              <th scope="col">When</th>
              <th scope="col">What happened</th>
              <th scope="col">Added</th>
              <th scope="col">Removed</th>
              <th scope="col">Rows</th>
              <th scope="col">Open</th>
            </tr>
          </thead>
          <tbody>
            {newest.map((s) => (
              <tr key={s.snapshot_id}>
                <td>
                  <input type="checkbox" aria-label={`Compare version ${number(s.snapshot_id)}`} checked={pick.includes(s.snapshot_id)} onChange={() => toggle(s.snapshot_id)} />
                </td>
                <td className="num">{number(s.snapshot_id)}</td>
                <td>{new Date(s.timestamp_ms).toLocaleString()}</td>
                <td>{did(s)}</td>
                <td className="num">{s.added_records}</td>
                <td className="num">{s.deleted_records}</td>
                <td className="num">{s.total_records}</td>
                <td>
                  <button className="ghost small" aria-label={`Rows of version ${number(s.snapshot_id)}`} onClick={() => void guard(async () => setSample({ id: s.snapshot_id, data: await api.sampleAt(name, s.snapshot_id) }))}>
                    Rows
                  </button>
                  <button className="ghost small" aria-label={`Query version ${number(s.snapshot_id)}`} onClick={() => go?.(`/queries?table=${encodeURIComponent(name)}&snapshot=${s.snapshot_id}`)}>
                    Query
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="row">
        <button className="primary" disabled={pick.length !== 2} onClick={() => void guard(async () => setDiff(await api.diff(name, a, b)))}>
          Compare the two selected
        </button>
        <span className="muted small">{pick.length === 2 ? `version ${number(a)} → ${number(b)}` : "Tick two versions to see what changed between them."}</span>
      </div>
      {sample && (
        <section aria-label={`Rows of version ${number(sample.id)}`}>
          <h3>Rows of version {number(sample.id)}</h3>
          <DataTable caption={`Rows of version ${number(sample.id)}`} columns={sample.data.columns} types={sample.data.types} rows={sample.data.rows} />
        </section>
      )}
      {diff && <DiffView d={diff} label={(id) => `Version ${number(id)}`} />}
    </div>
  );
}

export function DiffView({ d, label = (id) => `Version ${id}` }: { d: Diff; label?: (id: string) => string }) {
  const s = d.schema;
  const schemaChanged = s.added.length + s.dropped.length + s.renamed.length + s.retyped.length > 0;
  return (
    <section aria-label="Changes between versions">
      <h3>
        {label(String(d.from))} → {label(String(d.to)).toLowerCase()}
      </h3>
      <p role="status">
        {d.rows_from.toLocaleString()} → {d.rows_to.toLocaleString()} rows.{" "}
        <strong>{d.added?.toLocaleString()} added</strong>, <strong>{d.deleted?.toLocaleString()} removed</strong>
        {d.exact ? " (rows compared one by one)" : ""}.
      </p>
      {d.note && <p className="muted">{d.note}</p>}
      <h4>Columns</h4>
      {!schemaChanged ? (
        <p className="muted">No column changed.</p>
      ) : (
        <ul aria-label="Column changes">
          {s.added.map((c) => <li key={`a${c.name}`}>added column <code>{c.name}</code> ({c.type})</li>)}
          {s.dropped.map((c) => <li key={`d${c.name}`}>removed column <code>{c.name}</code> ({c.type})</li>)}
          {s.renamed.map((c) => <li key={`r${c.to}`}>renamed <code>{c.from}</code> to <code>{c.to}</code></li>)}
          {s.retyped.map((c) => <li key={`t${c.name}`}>column <code>{c.name}</code> changed type from {c.from} to {c.to}</li>)}
        </ul>
      )}
      {d.columns && d.added_sample && d.added_sample.length > 0 && <DataTable caption="Rows added (sample)" columns={d.columns} types={d.types} rows={d.added_sample} />}
      {d.columns && d.deleted_sample && d.deleted_sample.length > 0 && <DataTable caption="Rows removed (sample)" columns={d.columns} types={d.types} rows={d.deleted_sample} />}
    </section>
  );
}
