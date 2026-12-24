import { useState } from "react";
import { api, type Diff, type Sample, type Snapshot } from "./api";
import { DataTable, ErrorNote } from "./components";

/** Snapshot history with the ways to look at an older version: its rows, a query as of it, and what changed between two. */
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
  const [a, b] = pick.length === 2 ? [...pick].sort((x, y) => snapshots.findIndex((s) => s.snapshot_id === x) - snapshots.findIndex((s) => s.snapshot_id === y)) : ["", ""];
  return (
    <div>
      <ErrorNote error={error} />
      <div className="table-wrap">
        <table aria-label="Snapshot history">
          <thead>
            <tr>
              <th scope="col">compare</th>
              <th scope="col">when</th>
              <th scope="col">operation</th>
              <th scope="col">added</th>
              <th scope="col">deleted</th>
              <th scope="col">total rows</th>
              <th scope="col">snapshot id</th>
              <th scope="col">open</th>
            </tr>
          </thead>
          <tbody>
            {newest.map((s) => (
              <tr key={s.snapshot_id}>
                <td>
                  <input type="checkbox" aria-label={`Compare snapshot ${s.snapshot_id}`} checked={pick.includes(s.snapshot_id)} onChange={() => toggle(s.snapshot_id)} />
                </td>
                <td>{new Date(s.timestamp_ms).toLocaleString()}</td>
                <td>{s.operation}</td>
                <td className="num">{s.added_records}</td>
                <td className="num">{s.deleted_records}</td>
                <td className="num">{s.total_records}</td>
                <td>{String(s.snapshot_id)}</td>
                <td>
                  <button className="ghost small" aria-label={`Rows as of snapshot ${s.snapshot_id}`} onClick={() => void guard(async () => setSample({ id: s.snapshot_id, data: await api.sampleAt(name, s.snapshot_id) }))}>
                    Rows
                  </button>
                  <button className="ghost small" aria-label={`Query as of snapshot ${s.snapshot_id}`} onClick={() => go?.(`/sql?table=${encodeURIComponent(name)}&snapshot=${s.snapshot_id}`)}>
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
        <span className="muted small">{pick.length === 2 ? `snapshot ${a} → ${b}` : "Tick two snapshots to see what changed between them."}</span>
      </div>
      {sample && (
        <section aria-label={`Rows as of snapshot ${sample.id}`}>
          <h3>Rows as of snapshot {sample.id}</h3>
          <DataTable caption={`Sample as of ${sample.id}`} columns={sample.data.columns} types={sample.data.types} rows={sample.data.rows} />
        </section>
      )}
      {diff && <DiffView d={diff} />}
    </div>
  );
}

export function DiffView({ d }: { d: Diff }) {
  const s = d.schema;
  const schemaChanged = s.added.length + s.dropped.length + s.renamed.length + s.retyped.length > 0;
  return (
    <section aria-label="Changes between snapshots">
      <h3>
        Snapshot {d.from} → {d.to}
      </h3>
      <p role="status">
        {d.rows_from.toLocaleString()} → {d.rows_to.toLocaleString()} rows.{" "}
        <strong>{d.added?.toLocaleString()} added</strong>, <strong>{d.deleted?.toLocaleString()} deleted</strong>
        {d.exact ? " (rows compared one by one)" : ""}.
      </p>
      {d.note && <p className="muted">{d.note}</p>}
      <h4>Schema</h4>
      {!schemaChanged ? (
        <p className="muted">No schema change.</p>
      ) : (
        <ul aria-label="Schema changes">
          {s.added.map((c) => <li key={`a${c.name}`}>added column <code>{c.name}</code> ({c.type})</li>)}
          {s.dropped.map((c) => <li key={`d${c.name}`}>dropped column <code>{c.name}</code> ({c.type})</li>)}
          {s.renamed.map((c) => <li key={`r${c.to}`}>renamed <code>{c.from}</code> to <code>{c.to}</code></li>)}
          {s.retyped.map((c) => <li key={`t${c.name}`}>column <code>{c.name}</code> changed type from {c.from} to {c.to}</li>)}
        </ul>
      )}
      {d.columns && d.added_sample && d.added_sample.length > 0 && <DataTable caption="Rows added (sample)" columns={d.columns} types={d.types} rows={d.added_sample} />}
      {d.columns && d.deleted_sample && d.deleted_sample.length > 0 && <DataTable caption="Rows deleted (sample)" columns={d.columns} types={d.types} rows={d.deleted_sample} />}
    </section>
  );
}
