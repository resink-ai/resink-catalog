import { useEffect, useState } from "react";
import { api, type Overview, type Source } from "./api";
import { Icon } from "./icons";
import { importNotes } from "./importNotes";
import { attention, spreadsheetText, unreadSpreadsheets } from "./attention";
import { attentionText } from "./Health";
import { Badge, ErrorNote } from "./components";
import { bytes, fileName, partName, plural, sourceName } from "./format";
import { questionLink } from "./QuestionPanel";
import { SampleCard } from "./SampleCard";
import { Welcome } from "./Welcome";

const PROBLEM_TONE: Record<string, "bad" | "warn"> = { error: "bad", missing: "bad" };

/**
 * The first page, calm on purpose: one line that says whether everything is fine, what needs attention (the same count
 * as the sidebar, waiting files first), what is here, and the last imports with what they noted. What was sent to the
 * cloud shows only for people who use it.
 */
export function Home({ go }: { go: (to: string) => void }) {
  const [ov, setOv] = useState<Overview | null>(null);
  const [waiting, setWaiting] = useState<Source[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [cloud, setCloud] = useState(false);
  const [unread, setUnread] = useState<Source[]>([]); // spreadsheets the app could not read: one calm line
  const [loads, setLoads] = useState(0); // read again when the sample is added or removed
  const reload = () => setLoads((n) => n + 1);
  const [gone, setGone] = useState<string | null>(null); // "The sample is removed.", shown on the page that follows
  const removed = (message: string) => {
    setGone(message);
    reload();
  };
  useEffect(() => {
    api.sources().then((all) => setUnread(unreadSpreadsheets(all)), () => setUnread([]));
    api.overview().then(setOv).catch((e) => setError(e.message));
    api.questions().then(setWaiting).catch(() => setWaiting([]));
    api.cloud().then((c) => setCloud(c.signed_in), () => setCloud(false));
  }, [loads]);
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
  const last = ov.recent_imports[0]?.at;
  const pushes = cloud || ov.recent_pushes.length > 0;
  const noted = new Set<string>(); // a data set imported several times shows its notes once, on its latest import
  const notesOf = (table: string) => {
    if (noted.has(table)) return null;
    noted.add(table);
    const n = importNotes(table);
    return n ? n.notes.join(" · ") : null;
  };
  const anyNotes = ov.recent_imports.some((r) => importNotes(r.table)); // no column of empty cells
  if (c.tables === 0 && c.sources === 0 && todo.count === 0) return <Welcome go={go} onSample={reload} notice={gone} />; // nothing yet: one thing to do
  return (
    <div>
      {c.tables === 0 && <Welcome go={go} onSample={reload} notice={gone} />}
      <h2>Home</h2>
      {gone && c.tables > 0 && <p role="status" className="notice">{gone}</p>}
      <SampleCard key={loads} go={go} onRemoved={removed} />
      {todo.count === 0 ? (
        <div className="health ok home-status" role="status">
          <Icon name="check" />
          <span>
            <strong>Everything is fine</strong>
            <span className="muted">Nothing needs your attention.{last ? ` Last import ${when(last)}.` : ""}</span>
          </span>
        </div>
      ) : (
        <div className="health warn home-status" role="status">
          <Icon name="warn" />
          <span>
            <strong>{attentionText(todo.count)}</strong>
            <span className="muted">{todo.waiting.length > 0 ? "Files are waiting for your answer before they are imported." : "Each one below says what happened and where to fix it."}</span>
          </span>
        </div>
      )}
      {unread.length > 0 && (
        <p className="home-aside" aria-label="Spreadsheets not imported">
          <span className="muted">{spreadsheetText(unread)}</span> {link(`/data/folders?source=${unread[0].id}`, "See why in Folders")}
        </p>
      )}
      {(ov.folders_not_here ?? 0) > 0 && (
        <p className="home-aside" aria-label="Folders not on this computer">
          <span className="muted">
            The files of {plural(ov.folders_not_here!, "folder")} are not on this computer. Your data sets are complete.
          </span>
        </p>
      )}
      <div className="stats" aria-label="Counts">
        {stat(c.namespaces === 1 ? "folder" : "folders", c.namespaces.toLocaleString())}
        {stat(c.tables === 1 ? "data set" : "data sets", c.tables.toLocaleString())}
        {stat(c.rows === 1 ? "row" : "rows", c.rows.toLocaleString())}
        {stat("on disk", bytes(c.size_bytes))}
      </div>

      {todo.count > 0 && (
        <section aria-label="Problems to act on">
          <h3>What to do</h3>
          <ul className="problems">
              {todo.waiting.length > 0 && (
                <li>
                  <Badge tone="warn">{todo.waiting.length}</Badge> <strong>{todo.waiting.length === 1 ? "File waiting for your answer" : "Files waiting for your answer"}</strong>
                  <ul aria-label="Files waiting for your answer">
                    {todo.waiting.map((w) => (
                      <li key={w.id} className="small">
                        <code>{fileName(w.path)}</code>
                        {w.member ? `, ${partName(w.path, w.member)}` : ""}{" "}
                        {link(questionLink(w.id), "Answer the question", `Answer the question about ${sourceName(w.path, w.member)}`)}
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
                        {i.member ? `, ${partName(i.path, i.member)}` : ""} <span className="muted">{i.why ?? ""}</span>
                      </li>
                    ))}
                    {p.count > p.items.length && <li className="muted small">and {p.count - p.items.length} more</li>}
                  </ul>
                </li>
              ))}
          </ul>
        </section>
      )}

      <div className={pushes ? "two" : undefined}>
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
                    {anyNotes && <th scope="col">Notes</th>}
                  </tr>
                </thead>
                <tbody>
                  {ov.recent_imports.map((r, i) => (
                    <tr key={i}>
                      <td>{link(`/data/${r.table}`, r.table)}</td>
                      <td className="num">{r.rows === null ? "?" : r.rows.toLocaleString()}</td>
                      <td>{when(r.at)}</td>
                      {anyNotes && <td className="small">{notesOf(r.table)}</td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
        {pushes && <section aria-label="Sent to cloud">
          <h3>Sent to cloud</h3>
          {ov.recent_pushes.length === 0 ? (
            <p className="muted">Nothing sent yet.</p>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th scope="col">Data set</th>
                    <th scope="col">To</th>
                    <th scope="col">Sent</th>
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
        </section>}
      </div>
    </div>
  );
}
