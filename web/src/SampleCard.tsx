import { useCallback, useEffect, useState } from "react";
import { api, type SampleState } from "./api";
import { ErrorNote } from "./components";
import { dataChanged } from "./Health";
import { did } from "./Versions";

type Present = Extract<SampleState, { present: true }>;

/** A query that ran, its SQL shown, with a link that opens it in Queries as it ran. */
type Ran = { sql: string; asOf?: { table: string; snapshot: string } };

/** The sample's queries, in the sample's own data set folder (another name when the person has a sample_orders). */
export function sampleQueries(ns: string) {
  return {
    total: `select count(*) as orders, sum(amount_usd) as total from ${ns}.orders`,
    byCustomer:
      `select c.name, sum(o.amount_usd) as total from ${ns}.orders o join ${ns}.customers c using (customer_id) ` +
      "group by c.name order by c.name",
  };
}

const money = (v: unknown) => (v === null || v === undefined ? "no amount" : `${String(v)} USD`); // never rounded

/** Runs the SQL; the card's numbers come only from what it returns. */
async function run(sql: string, asOf?: Ran["asOf"]) {
  return api.query(sql, undefined, asOf ? { asOf: { [asOf.table]: asOf.snapshot } } : {});
}

function SqlShown({ ran, title, go }: { ran: Ran; title: string; go: (to: string) => void }) {
  const q = new URLSearchParams({ sql: ran.sql, title, ...(ran.asOf ? { table: ran.asOf.table, snapshot: ran.asOf.snapshot } : {}) });
  return (
    <div className="sample-sql">
      <code className="small">{ran.sql}</code>{" "}
      <a href={`/queries?${q}`} onClick={(e) => { e.preventDefault(); go(`/queries?${q}`); }}>
        Open in Queries
      </a>
    </div>
  );
}

type Line = { text: string; ran: Ran; title: string };

/**
 * The sample's three steps, on Home until the sample is removed: see the total, load the next export, look at the
 * earlier version. Every number on it comes from a query that ran, so a sample the person changed shows what is there.
 */
export function SampleCard({ go, onRemoved }: { go: (to: string) => void; onRemoved?: (message: string) => void }) {
  const [s, setS] = useState<SampleState | null>(null);
  const [step1, setStep1] = useState<Line[] | null>(null);
  const [step2, setStep2] = useState<Line[] | null>(null);
  const [step3, setStep3] = useState<Line[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const [removed, setRemoved] = useState<string | null>(null);

  const guard = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const totals = useCallback(async (p: Present): Promise<Line[]> => {
    const q = sampleQueries(p.namespace);
    const [t, c] = await Promise.all([run(q.total), run(q.byCustomer)]);
    const [n, sum] = t.rows[0] ?? [0, null];
    const each = c.rows.map(([name, v]) => `${String(name)} ${String(v ?? "no amount")}`).join(", ");
    return [
      { text: `${Number(n).toLocaleString()} orders, ${money(sum)} in all.`, ran: { sql: q.total }, title: `${p.name}: total` },
      { text: `By customer: ${each} USD`, ran: { sql: q.byCustomer }, title: `${p.name}: by customer` },
    ];
  }, []);

  const replaced = useCallback(
    async (p: Present): Promise<Line[]> => {
      const info = await api.table(`${p.namespace}.orders`);
      const last = info.snapshots[info.snapshots.length - 1];
      const [total, byCustomer] = await totals(p);
      const sum = total.text.replace(/^.*?, (.*) in all\.$/, "$1");
      return [
        { text: `${last ? did(last) : "Loaded"}. The total is now ${sum}.`, ran: total.ran, title: total.title },
        byCustomer,
      ];
    },
    [totals],
  );

  useEffect(() => {
    api.sampleState().then(
      async (st) => {
        setS(st);
        if (st.present && st.next_loaded) setStep2(await replaced(st).catch(() => null));
      },
      () => setS({ present: false }),
    );
  }, [replaced]);

  if (removed) return <p role="status" className="notice">{removed}</p>;
  if (!s || !s.present) return null;
  const q = sampleQueries(s.namespace);

  const earlier = async () => {
    const info = await api.table(`${s.namespace}.orders`);
    const before = info.snapshots[info.snapshots.length - 2];
    if (!before) throw new Error("orders has no earlier version.");
    const asOf = { table: `${s.namespace}.orders`, snapshot: before.snapshot_id };
    const [now, then] = await Promise.all([run(q.total), run(q.total, asOf)]);
    const [n1, t1] = now.rows[0] ?? [0, null];
    const [n0, t0] = then.rows[0] ?? [0, null];
    setStep3([
      {
        text: `${Number(n1).toLocaleString()} orders, ${money(t1)} now; ${Number(n0).toLocaleString()} orders, ${money(t0)} in the earlier version.`,
        ran: { sql: q.total, asOf },
        title: `${s.name}: earlier version`,
      },
    ]);
  };

  const lines = (ls: Line[] | null) =>
    ls?.map((l) => (
      <div key={l.title} className="sample-result">
        <p>
          <strong>{l.text}</strong>
        </p>
        <SqlShown ran={l.ran} title={l.title} go={go} />
      </div>
    ));

  return (
    <section className="card sample" aria-label={s.name}>
      <h3>{s.name}</h3>
      {s.namespace !== "sample_orders" && (
        <p className="muted small">It is called {s.name} because a data set folder sample_orders of your own is already here; that one is not touched.</p>
      )}
      <ErrorNote error={error} />
      <ol className="sample-steps">
        <li>
          <h4>See the total</h4>
          <p>Add up the amounts of the sample's orders.</p>
          <button disabled={busy} onClick={() => void guard(async () => setStep1(await totals(s)))}>
            Show the total
          </button>
          {lines(step1)}
        </li>
        <li>
          <h4>Load the next export</h4>
          <p>The shop exports its orders again: the same 3 orders and 1 new one. Loading it replaces the rows of orders. The earlier version is kept.</p>
          {!s.next_loaded && (
            <button
              disabled={busy}
              onClick={() =>
                void guard(async () => {
                  await api.sampleNext();
                  const next = { ...s, next_loaded: true };
                  setS(next);
                  setStep2(await replaced(next));
                  dataChanged();
                })
              }
            >
              Load the next export
            </button>
          )}
          {lines(step2)}
        </li>
        <li>
          <h4>Look at the earlier version</h4>
          <p>Every import is kept as a version. Open the version before the next export and see its total; the current data stays as it is.</p>
          <button disabled={busy || !s.next_loaded} onClick={() => void guard(earlier)}>
            Open the earlier version
          </button>
          {lines(step3)}
          {step3 && (
            <div className="sample-end">
              <p>Now try your own files</p>
              <button className="primary" onClick={() => go("/data/folders")}>
                Add your files
              </button>
            </div>
          )}
        </li>
      </ol>
      {asking ? (
        <div role="alertdialog" aria-label="Remove the sample" className="warn-note">
          <p>
            Remove the sample? This deletes the folder {s.name} with its {s.tables.length} data sets and their versions. Your own data is not touched.
          </p>
          <div className="row">
            <button
              className="primary"
              disabled={busy}
              onClick={() =>
                void guard(async () => {
                  const r = await api.removeSample();
                  const kept = r.kept.length ? ` ${r.kept.length === 1 ? "Your data set" : "Your data sets"} ${r.kept.join(", ")} in ${s.name} ${r.kept.length === 1 ? "stays" : "stay"}.` : "";
                  if (onRemoved) onRemoved(`The sample is removed.${kept}`); // the page says it where it goes next
                  else setRemoved(`The sample is removed.${kept}`);
                  dataChanged();
                })
              }
            >
              Remove the sample
            </button>
            <button disabled={busy} onClick={() => setAsking(false)}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <button className="ghost" onClick={() => setAsking(true)}>
          Remove the sample
        </button>
      )}
    </section>
  );
}

/** "Try with sample orders": the sample's files go into a data set folder of their own. */
export function TrySample({ onAdded, plain }: { onAdded: (s: SampleState) => void; plain?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const add = () => {
    setBusy(true);
    setError(null);
    api
      .addSample()
      .then((s) => {
        dataChanged();
        onAdded(s);
      })
      .catch((e) => setError((e as Error).message))
      .finally(() => setBusy(false));
  };
  return plain ? (
    <p className="sample-link">
      <a href="/" aria-disabled={busy || undefined} onClick={(e) => { e.preventDefault(); if (!busy) add(); }}>
        Try with sample orders
      </a>
      <ErrorNote error={error} />
    </p>
  ) : (
    <div className="sample-try">
      <button onClick={add} disabled={busy}>
        Try with sample orders
      </button>
      <p className="muted small">Two small files that come with the app: 2 customers and 3 orders. They go into their own data set folder, Sample orders, apart from your data. Works without the internet.</p>
      <ErrorNote error={error} />
    </div>
  );
}
