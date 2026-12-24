import { useEffect, useState } from "react";
import { api, type Author, type Details, type Explore, type Note, type Sample, type TableInfo } from "./api";
import { Badge, DataTable, ErrorNote } from "./components";
import { bytes } from "./format";
import { ProfilePanel } from "./ProfilePanel";
import { PushPanel } from "./PushPanel";
import { Versions } from "./Versions";
import { Tree } from "./Tree";

type Tab = "schema" | "sample" | "details" | "profile" | "snapshots" | "push" | "notes";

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
      <section aria-label="Tables" className="list">
        <h2>Tables</h2>
        {empty && (
          <p className="muted">
            No tables yet. Add a folder of CSV or Parquet files under <a href="/folders" onClick={(e) => { e.preventDefault(); go("/folders"); }}>Folders</a>.
          </p>
        )}
        {!empty && <Tree data={data} selected={selected} go={go} />}
      </section>
      <section aria-label="Table detail" className="detail">
        {selected && (
          <button className="ghost back" onClick={() => go("/tables")}>
            ← All tables
          </button>
        )}
        {selected ? <TableDetail key={selected} name={selected} go={go} /> : <p className="muted">Select a table.</p>}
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
    <div className="row" aria-label="Table actions">
      {mode === null && (
        <>
          <button onClick={() => { setMode("rename"); setTo(name); }}>Rename</button>
          <button onClick={() => setMode("drop")}>Drop table</button>
        </>
      )}
      {mode === "rename" && (
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            void run(async () => `/tables/${(await api.renameTable(name, to.trim())).to}`);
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
        <div role="alertdialog" aria-label={`Drop ${name}`} className="row">
          <span>
            Drop <code>{name}</code> and delete its data? The files it came from stay and are marked dropped; scan offers to import
            them again or to forget them.
          </span>
          <button className="danger" disabled={busy} onClick={() => void run(async () => { await api.dropTable(name); return "/tables"; })}>
            Drop table
          </button>
          <button onClick={() => setMode(null)}>Cancel</button>
        </div>
      )}
      <ErrorNote error={error} />
    </div>
  );
}

export function TableDetail({ name, go }: { name: string; go?: (to: string) => void }) {
  const [tab, setTab] = useState<Tab>("schema");
  const [info, setInfo] = useState<TableInfo | null>(null);
  const [sample, setSample] = useState<Sample | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reload = () => api.table(name).then(setInfo).catch((e) => setError(e.message));

  useEffect(() => {
    api.table(name).then(setInfo).catch((e) => setError(e.message));
  }, [name]);
  useEffect(() => {
    if (tab === "sample" && !sample) api.sample(name).then(setSample).catch((e) => setError(e.message));
  }, [tab, sample, name]);

  if (error) return <ErrorNote error={error} />;
  if (!info) return <p className="muted">Loading…</p>;
  return (
    <div>
      <h2>
        {info.name}{" "}
        {info.push_ready ? <Badge tone="ok">ready to push</Badge> : <Badge tone="warn">not pushable: {info.push_blockers.join(", ")}</Badge>}
      </h2>
      <div className="row">
        <button className="primary" onClick={() => go?.(`/sql?table=${encodeURIComponent(info.name)}`)}>
          Query this table
        </button>
      </div>
      <TableActions name={info.name} go={go} />
      {info.tags.length > 0 && <TagList tags={info.tags} />}
      <div role="tablist" aria-label="Table views" className="tabs">
        {(["schema", "sample", "details", "profile", "snapshots", "push", "notes"] as Tab[]).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}>
            {t === "schema" ? "Schema" : t === "sample" ? "Sample rows" : t === "details" ? "Details" : t === "profile" ? "Data profile" : t === "push" ? "Push" : t === "snapshots" ? "Snapshot history" : `Notes and tags (${info.notes_total + info.tags.length})`}
          </button>
        ))}
      </div>
      <div role="tabpanel">
        {tab === "schema" && (
          <DataTable
            caption="Schema"
            columns={["column", "type", "required", "about"]}
            rows={info.schema.map((f) => [f.name, f.type, f.required ? "yes" : "no", f.about ?? ""])}
          />
        )}
        {tab === "sample" && (sample ? <DataTable caption="Sample rows" columns={sample.columns} types={sample.types} rows={sample.rows} /> : <p className="muted">Loading…</p>)}
        {tab === "details" && <DetailsPanel d={info.details} go={go} />}
        {tab === "push" && <PushPanel name={info.name} blockers={info.push_blockers} />}
        {tab === "profile" && <ProfilePanel name={info.name} />}
        {tab === "snapshots" && <Versions name={info.name} snapshots={info.snapshots} go={go} />}
        {tab === "notes" && <Annotations info={info} onChange={() => void reload()} />}
      </div>
    </div>
  );
}

const when = (ms: number) => new Date(ms).toLocaleString();

export function DetailsPanel({ d, go }: { d: Details; go?: (to: string) => void }) {
  const rows: [string, React.ReactNode][] = [
    ["Namespace", d.namespace],
    ["Size on disk", `${bytes(d.size_bytes)} (${d.size_bytes.toLocaleString()} bytes)`],
    ["Data files", d.data_files.toLocaleString()],
    ["Format", d.format],
    ["Location", <code key="l">{d.location}</code>],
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
      <dl className="facts" aria-label="Details">
        {rows.map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
      <h3>Source files</h3>
      {d.sources.length === 0 ? (
        <p className="muted">This table was not imported from a file.</p>
      ) : (
        <ul aria-label="Source files">
          {d.sources.map((s) => (
            <li key={s.id}>
              <code>{s.path}</code>
              {s.member ? ` (table ${s.member})` : ""} <Badge tone={s.status === "imported" ? "ok" : "warn"}>{s.status}</Badge>{" "}
              <a href="/folders" onClick={(e) => { e.preventDefault(); go?.("/folders"); }}>Open in Folders</a>
            </li>
          ))}
        </ul>
      )}
      {(d.last_import_notes ?? []).some((x) => x.notes.length > 0) && (
        <>
          <h3>Notes of the last import</h3>
          <ul aria-label="Notes of the last import">
            {(d.last_import_notes ?? [])
              .filter((x) => x.notes.length > 0)
              .map((x) => (
                <li key={x.source_id}>
                  <code>{x.file}</code>
                  {x.at ? ` (${new Date(x.at).toLocaleString()})` : ""}
                  <ul>
                    {x.notes.map((n, i) => (
                      <li key={i}>{n}</li>
                    ))}
                  </ul>
                </li>
              ))}
          </ul>
        </>
      )}
    </div>
  );
}

/** Who wrote something: the AI's words are marked, so the user always knows what a person did not say. */
export function AuthorBadge({ author }: { author: Author }) {
  return author === "ai" ? (
    <Badge tone="info">
      <span aria-label="written by ai">ai</span>
    </Badge>
  ) : (
    <Badge tone="ok">
      <span aria-label="written by you">you</span>
    </Badge>
  );
}

export function TagList({ tags }: { tags: { tag: string; source: Author }[] }) {
  return (
    <ul className="tag-list" aria-label="Tags">
      {tags.map((t) => (
        <li key={t.tag} className={`tag ${t.source}`}>
          {t.tag}
          {t.source === "ai" && <span className="tag-ai" aria-label="written by ai">ai</span>}
        </li>
      ))}
    </ul>
  );
}

function Annotations({ info, onChange }: { info: TableInfo; onChange: () => void }) {
  const [tag, setTag] = useState("");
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
      <h3>Tags</h3>
      <ul className="tag-list" aria-label="Tags (editable)">
        {info.tags.map((t) => (
          <li key={t.id} className={`tag ${t.source}`}>
            {t.tag} <AuthorBadge author={t.source} />
            <button className="ghost small" aria-label={`Remove tag ${t.tag}`} onClick={() => void run(() => api.removeTag(t.id))}>
              ×
            </button>
          </li>
        ))}
      </ul>
      <form className="row" onSubmit={(e) => { e.preventDefault(); if (tag.trim()) void run(async () => { await api.addTags(info.name, tag.split(",")); setTag(""); }); }}>
        <label htmlFor="new-tag">Add tags (comma separated)</label>
        <input id="new-tag" value={tag} onChange={(e) => setTag(e.target.value)} />
        <button type="submit" disabled={!tag.trim()}>Add</button>
      </form>
      <h3>Notes</h3>
      {notes.length === 0 && <p className="muted">No notes yet.</p>}
      <ul className="notes">
        {notes.map((n) => (
          <li key={n.id} className={`note ${n.author}`}>
            <div className="row between">
              <span>
                <AuthorBadge author={n.author} /> <strong>{n.target === info.name ? "table" : n.target.slice(info.name.length + 1)}</strong>{" "}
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
            <option value={info.name}>the table</option>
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
