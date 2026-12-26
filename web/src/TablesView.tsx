import { useEffect, useState } from "react";
import { api, type Author, type Details, type Explore, type Note, type Sample, type TableInfo } from "./api";
import { Badge, DataTable, EMPTY_TABLE, ErrorNote, NotCompleteLine, statusTone, statusWords, typeWords } from "./components";
import { bytes, fileName, partName, plural } from "./format";
import { Icon } from "./icons";
import { importNotes } from "./importNotes";
import { ProfilePanel } from "./ProfilePanel";
import { PushPanel } from "./PushPanel";
import { Versions } from "./Versions";
import { Tree } from "./Tree";

type Tab = "rows" | "columns" | "notes" | "versions" | "profile" | "cloud";

const TABS: [Tab, string][] = [
  ["rows", "Rows"],
  ["columns", "Columns"],
  ["notes", "Notes"],
  ["versions", "Versions"],
  ["profile", "Data profile"],
  ["cloud", "Cloud"],
];

/** "shop.orders" is shown as the data set "orders" in the folder "shop". */
export const splitName = (name: string) => {
  const i = name.indexOf(".");
  return i < 0 ? { folder: "", short: name } : { folder: name.slice(0, i), short: name.slice(i + 1) };
};

export function TablesView({ selected, go }: { selected: string | null; go: (to: string) => void }) {
  const [data, setData] = useState<Explore | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.explore().then(setData).catch((e) => setError(e.message));
  }, [selected]); // a rename or a drop changes the tree

  if (error) return <ErrorNote error={error} />;
  if (!data) return <p className="muted">Loading…</p>;
  const empty = data.namespaces.length === 0;
  return (
    <div className={`split${selected ? " has-selection" : ""}`}>
      <section aria-label="Data sets" className="list">
        <h2>Data sets</h2>
        {empty && (
          <p className="muted">
            No data yet. Add a folder of Excel, CSV, Parquet or SQLite files under <a href="/data/folders" onClick={(e) => { e.preventDefault(); go("/data/folders"); }}>Folders</a>.
          </p>
        )}
        {!empty && <Tree data={data} selected={selected} go={go} />}
      </section>
      <section aria-label="Data set" className="detail">
        {selected && (
          <button className="ghost back" onClick={() => go("/data")}>
            ← All data sets
          </button>
        )}
        {selected ? <TableDetail key={selected} name={selected} go={go} /> : <p className="muted">Choose a data set.</p>}
      </section>
    </div>
  );
}

/** Rename and drop. A drop deletes the table's data, so it asks first and says what stays. */
function TableActions({ name, go }: { name: string; go?: (to: string) => void }) {
  const [mode, setMode] = useState<"rename" | "drop" | null>(null);
  const [to, setTo] = useState(name);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async (fn: () => Promise<string>) => {
    setBusy(true);
    setError(null);
    try {
      go?.(await fn());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="row" aria-label="Data set actions">
      {mode === null && (
        <>
          <button onClick={() => { setMode("rename"); setTo(name); }}>Rename</button>
          <button className="danger" onClick={() => setMode("drop")}>Delete…</button>
        </>
      )}
      {mode === "rename" && (
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            void run(async () => `/data/${(await api.renameTable(name, to.trim())).to}`);
          }}
        >
          <label htmlFor="new-name">New name</label>
          <input id="new-name" value={to} onChange={(e) => setTo(e.target.value)} />
          <button type="submit" className="primary" disabled={busy || !to.trim() || to.trim() === name}>
            Rename
          </button>
          <button type="button" onClick={() => setMode(null)}>Cancel</button>
        </form>
      )}
      {mode === "drop" && (
        <div role="alertdialog" aria-label={`Delete ${splitName(name).short}`} className="row confirm">
          <span>
            Delete <strong>{splitName(name).short}</strong> from the app? The files it came from stay on your computer, untouched; Folders
            offers to import them again or to forget them.
          </span>
          <button className="danger" disabled={busy} onClick={() => void run(async () => { await api.dropTable(name); return "/data"; })}>
            Delete
          </button>
          <button onClick={() => setMode(null)}>Cancel</button>
        </div>
      )}
      <ErrorNote error={error} />
    </div>
  );
}

export function TableDetail({ name, go }: { name: string; go?: (to: string) => void }) {
  const [tab, setTab] = useState<Tab>("rows");
  const [info, setInfo] = useState<TableInfo | null>(null);
  const [sample, setSample] = useState<Sample | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sampleError, setSampleError] = useState<string | null>(null); // the rows could not be read: the rest of the page still works
  const [invited, setInvited] = useState(false); // the Cloud tab exists only in an app with a cloud invitation
  const reload = () => api.table(name).then(setInfo).catch((e) => setError(e.message));

  useEffect(() => {
    api.table(name).then(setInfo).catch((e) => setError(e.message));
  }, [name]);
  useEffect(() => {
    api.cloud().then((c) => setInvited(c.invited), () => setInvited(false));
  }, []);
  useEffect(() => {
    if (tab === "rows" && !sample && !sampleError) api.sample(name).then(setSample).catch((e) => setSampleError(e.message));
  }, [tab, sample, sampleError, name]);

  if (error) return <ErrorNote error={error} />;
  if (!info) return <p className="muted">Loading…</p>;
  const { folder, short } = splitName(info.name);
  const current = info.snapshots.length ? info.snapshots[info.snapshots.length - 1] : null;
  const link = (to: string, label: string) => (
    <a href={to} onClick={(e) => { e.preventDefault(); go?.(to); }}>
      {label}
    </a>
  );
  return (
    <div>
      <nav aria-label="Where this is" className="crumbs">
        {link("/data", "Data")} <span aria-hidden="true">›</span> <span>{folder || "Data sets"}</span> <span aria-hidden="true">›</span> <span>{short}</span>
      </nav>
      <div className="obj-head">
        <h2>{short}</h2>
        <div className="row">
          <button className="primary" onClick={() => go?.(`/queries?table=${encodeURIComponent(info.name)}`)}>
            Open in Queries
          </button>
        </div>
      </div>
      <p className="obj-facts muted">
        {current && <span><b>{current.total_records.toLocaleString()}</b> rows</span>}
        <span><b>{info.schema.length}</b> {info.schema.length === 1 ? "column" : "columns"}</span>
        {info.details && <span>Updated <b>{when(info.details.last_updated_ms)}</b></span>}
      </p>
      <TableActions name={info.name} go={go} />
      <ImportNote table={info.name} details={info.details} />
      <div className="obj-body">
      <div className="obj-main">
      <div role="tablist" aria-label="Data set views" className="tabs">
        {TABS.filter(([t]) => t !== "cloud" || invited).map(([t, label]) => (
          <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}>
            {t === "notes" ? `${label} (${info.notes_total})` : label}
          </button>
        ))}
      </div>
      <div role="tabpanel">
        {(tab === "rows" || tab === "profile") && <NotCompleteLine nc={info.not_complete} go={go ?? (() => {})} />}
        {tab === "rows" &&
          (sample ? (
            <>
              <DataTable caption="Rows" columns={sample.columns} types={sample.types} rows={sample.rows} empty={EMPTY_TABLE} />
              <p className="muted small">
                Showing {plural(sample.rows.length, "row")}
                {current ? ` of ${current.total_records.toLocaleString()}` : ""}. To see, filter or add up all rows, {link(`/queries?table=${encodeURIComponent(info.name)}`, "open it in Queries")}.
              </p>
            </>
          ) : sampleError ? (
            <ErrorNote error={sampleError} />
          ) : (
            <p className="muted">Loading…</p>
          ))}
        {tab === "columns" && (
          <>
            <DataTable caption="Columns" columns={["Column", "Holds", "About"]} rows={info.schema.map((f) => [f.name, typeWords(f.type), [f.unit && `Unit: ${f.unit}`, f.about].filter(Boolean).join(". ")])} />
            <ForDevelopers info={info} />
          </>
        )}
        {tab === "cloud" && invited && <PushPanel name={info.name} blockers={info.push_blockers} go={go} />}
        {tab === "profile" && <ProfilePanel name={info.name} />}
        {tab === "versions" && <Versions name={info.name} snapshots={info.snapshots} go={go} />}
        {tab === "notes" && <Annotations info={info} onChange={() => void reload()} />}
      </div>
      </div>
      <AboutPanel info={info} go={go} openNotes={() => setTab("notes")} />
      </div>
    </div>
  );
}

/** What the last import of this data set said, such as rows it left out; shown on the data set, not only in Folders.
 * The catalog keeps each file's notes, so every browser shows them; this browser's own copy is the fallback for an
 * engine that does not send them. */
export function ImportNote({ table, details }: { table: string; details?: Details | null }) {
  const kept = (details?.last_import_notes ?? []).filter((x) => x.notes.length > 0);
  if (kept.length) {
    const at = kept.map((x) => x.at).filter((x): x is string => !!x).sort().at(-1);
    return (
      <div className="import-note" role="note" aria-label="From the last import">
        <Icon name="info" />
        <div>
          <strong>From the last import</strong> {at && <span className="muted small">{new Date(at).toLocaleString()}</span>}
          <ul aria-label="Notes of the last import">
            {kept.map((x) =>
              x.notes.map((n, i) => (
                <li key={`${x.source_id}-${i}`}>
                  {kept.length > 1 && <code>{x.file}</code>}
                  {kept.length > 1 && ": "}
                  {n}
                </li>
              )),
            )}
          </ul>
        </div>
      </div>
    );
  }
  const n = importNotes(table);
  if (!n) return null;
  return (
    <div className="import-note" role="note" aria-label="From the last import">
      <Icon name="info" />
      <div>
        <strong>From the last import</strong> <span className="muted small">{new Date(n.at).toLocaleString()}</span>
        <ul>
          {n.notes.map((x) => (
            <li key={x}>{x}</li>
          ))}
        </ul>
      </div>
    </div>
  );
}

const WORST = ["error", "missing", "waiting", "clash", "changed"]; // a skipped source is information, not a state of the data set

/** About, beside the rows: its state, where it lives, what it was made from, and its notes. */
export function AboutPanel({ info, go, openNotes }: { info: TableInfo; go?: (to: string) => void; openNotes: () => void }) {
  const d = info.details;
  const worst = d ? WORST.find((w) => d.sources.some((s) => s.status === w)) : undefined;
  return (
    <aside className="about-panel card" aria-label="About">
      <h3>About</h3>
      {d && (
        <p>
          {worst ? <Badge tone={statusTone(worst)}>{statusWords(worst)}</Badge> : <Badge tone="ok">{d.sources.length ? "Up to date" : "Not from a file"}</Badge>}
        </p>
      )}
      {d && <DetailsPanel d={d} go={go} />}
      <p>
        {plural(info.notes_total, "note")}{" "}
        <button className="ghost small" onClick={openNotes}>
          {info.notes_total ? "Read the notes" : "Add a note"}
        </button>
      </p>
    </aside>
  );
}

/** The engine's words, for people who write SQL or use the catalog from other tools; folded away by default. */
export function ForDevelopers({ info }: { info: TableInfo }) {
  const d = info.details;
  return (
    <details className="dev">
      <summary>For developers</summary>
      <dl className="facts" aria-label="For developers">
        <div><dt>SQL name</dt><dd><code>{info.name}</code></dd></div>
        {d && (
          <>
            <div><dt>Namespace</dt><dd><code>{d.namespace}</code></dd></div>
            <div><dt>Format</dt><dd>{d.format}</dd></div>
            <div><dt>Location</dt><dd><code>{d.location}</code></dd></div>
            <div><dt>Data files</dt><dd>{d.data_files.toLocaleString()}</dd></div>
          </>
        )}
        <div><dt>Versions</dt><dd>{info.snapshots.length.toLocaleString()}</dd></div>
      </dl>
      <DataTable caption="Schema" columns={["column", "type", "required"]} rows={info.schema.map((f) => [f.name, f.type, f.required ? "yes" : "no"])} />
    </details>
  );
}

const when = (ms: number) => new Date(ms).toLocaleString();

export function DetailsPanel({ d, go }: { d: Details; go?: (to: string) => void }) {
  const rows: [string, React.ReactNode][] = [
    ["Folder", d.namespace],
    ["Size on disk", bytes(d.size_bytes)],
    ["Created", when(d.created_ms)],
    ["Last changed", when(d.last_updated_ms)],
    ["Last import", d.last_import ? new Date(d.last_import).toLocaleString() : "never imported from a file"],
  ];
  return (
    <div>
      {d.superseded && (
        <p className="badge warn" role="status">
          This table is {d.superseded}.
        </p>
      )}
      <dl className="facts" aria-label="Facts">
        {rows.map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
      <h4>Made from</h4>
      {d.sources.length === 0 ? (
        <p className="muted">This data set was not imported from a file.</p>
      ) : (
        <ul aria-label="Source files" className="sources">
          {d.sources.map((s) => (
            <li key={s.id}>
              <code title={s.path}>{fileName(s.path)}</code>
              {s.member ? `, ${partName(s.path, s.member)}` : ""} <Badge tone={statusTone(s.status)}>{statusWords(s.status)}</Badge>{" "}
              <a href="/data/folders" onClick={(e) => { e.preventDefault(); go?.("/data/folders"); }}>Open in Folders</a>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Who wrote something: the AI's words are marked, so the user always knows what a person did not say. */
export function AuthorBadge({ author }: { author: Author }) {
  return author === "ai" ? (
    <Badge tone="info">
      <span aria-label="written by ai">Written by AI</span>
    </Badge>
  ) : (
    <Badge tone="plain">
      <span aria-label="written by you">Written by you</span>
    </Badge>
  );
}

function Annotations({ info, onChange }: { info: TableInfo; onChange: () => void }) {
  const [note, setNote] = useState("");
  const [target, setTarget] = useState(info.name);
  const [error, setError] = useState<string | null>(null);
  const [more, setMore] = useState<{ notes: Note[]; next: number | null } | null>(null); // later pages
  useEffect(() => setMore(null), [info]); // a reload starts again from the first page
  const notes = [...info.notes, ...(more?.notes ?? [])];
  const next = more ? more.next : info.notes_next;
  const run = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      await fn();
      onChange();
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return (
    <div>
      <ErrorNote error={error} />
      <p className="muted small">
        Notes say what the data means: units, quirks, how it is used. Your AI reads them and can add its own, marked “Written by AI”.
      </p>
      {notes.length === 0 && <p className="muted">No notes yet.</p>}
      <ul className="notes">
        {notes.map((n) => (
          <li key={n.id} className={`note ${n.author}`}>
            <div className="row between">
              <span>
                <AuthorBadge author={n.author} /> <strong>{n.target === info.name ? "the data set" : `column ${n.target.slice(info.name.length + 1)}`}</strong>{" "}
                <span className="muted small">{new Date(n.created_at).toLocaleString()}</span>
              </span>
              <button className="ghost small" aria-label={`Delete note ${n.id}`} onClick={() => void run(() => api.removeNote(n.id))}>
                Delete
              </button>
            </div>
            <p>{n.body}</p>
          </li>
        ))}
      </ul>
      {next !== null && (
        <button
          className="ghost"
          onClick={() =>
            api
              .table(info.name, next)
              .then((page) => setMore({ notes: [...(more?.notes ?? []), ...page.notes], next: page.notes_next }))
              .catch((e) => setError((e as Error).message))
          }
        >
          Show more notes ({notes.length} of {info.notes_total})
        </button>
      )}
      <form onSubmit={(e) => { e.preventDefault(); if (note.trim()) void run(async () => { await api.addNote(info.name, note, target); setNote(""); }); }}>
        <div className="row">
          <label htmlFor="note-target">About</label>
          <select id="note-target" value={target} onChange={(e) => setTarget(e.target.value)}>
            <option value={info.name}>the data set</option>
            {info.schema.map((f) => (
              <option key={f.name} value={`${info.name}.${f.name}`}>
                column {f.name}
              </option>
            ))}
          </select>
        </div>
        <label htmlFor="new-note" className="sr-only">Note</label>
        <textarea id="new-note" rows={3} value={note} onChange={(e) => setNote(e.target.value)} placeholder="What is this data? Units, quirks, how it is used." />
        <button type="submit" disabled={!note.trim()}>Add note</button>
      </form>
    </div>
  );
}
