import { useState } from "react";
import { api, type Profile } from "./api";
import { ErrorNote } from "./components";

const pct = (x: number) => `${(x * 100).toFixed(x > 0 && x < 0.001 ? 2 : 1)}%`;

/** Per column: nulls, distinct count, range, and the commonest text values. Computed when asked, on a sample of big tables. */
export function ProfilePanel({ name }: { name: string }) {
  const [p, setP] = useState<Profile | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      setP(await api.profile(name));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div>
      <p className="muted">
        A profile is computed when you ask, with DuckDB, on at most the first 200,000 rows and within 20 seconds, so a large table is
        sampled and a huge one cannot tie up the catalog. Distinct counts are approximate.
      </p>
      <button className="primary" onClick={() => void run()} disabled={busy}>
        {p ? "Profile again" : "Profile this table"}
      </button>
      {busy && <span role="status" className="muted"> Profiling…</span>}
      <ErrorNote error={error} />
      {p && (
        <div>
          <p role="status">
            {p.sampled ? (
              <strong>Sampled: the first {p.rows_profiled.toLocaleString()} of {p.rows_total.toLocaleString()} rows.</strong>
            ) : (
              <>All {p.rows_total.toLocaleString()} rows.</>
            )}
            {p.timed_out && <strong> Stopped after {p.seconds_limit} seconds: the last columns are not profiled.</strong>}
          </p>
          <div className="table-wrap">
            <table aria-label="Column profile">
              <thead>
                <tr>
                  <th scope="col">column</th>
                  <th scope="col">type</th>
                  <th scope="col">nulls</th>
                  <th scope="col">distinct (approx.)</th>
                  <th scope="col">min</th>
                  <th scope="col">max</th>
                  <th scope="col">top values</th>
                </tr>
              </thead>
              <tbody>
                {p.columns.map((c) => (
                  <tr key={c.name}>
                    <th scope="row">{c.name}</th>
                    <td>{c.type}</td>
                    <td>
                      <span className="bar" title={`${c.nulls} nulls`}>
                        <span style={{ width: `${Math.round(c.null_share * 100)}%` }} />
                      </span>{" "}
                      {pct(c.null_share)}
                    </td>
                    <td className="num">{c.unfinished ? "–" : c.distinct?.toLocaleString() ?? "–"}</td>
                    <td>{c.min ?? ""}</td>
                    <td>{c.max ?? ""}</td>
                    <td>{c.error ? <span className="error">{c.error}</span> : c.top.map((t) => `${t.value} (${t.count})`).join(", ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
