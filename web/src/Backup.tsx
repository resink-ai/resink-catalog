import { useEffect, useRef, useState } from "react";
import { api, type BackupCheck, type BackupState, type SetAside } from "./api";
import { Badge, ErrorNote } from "./components";
import { desktop } from "./desktop";
import { bytes, plural } from "./format";

const when = (at: string) => new Date(at).toLocaleString();
const sets = (n: number | null) => (n === null ? "" : `${plural(n, "data set")}, `);

/** A folder: the system's own window in the desktop app, a typed path in a browser. */
function FolderField({ id, label, button, busy, onFolder }: { id: string; label: string; button: string; busy: boolean; onFolder: (path: string) => void }) {
  const shell = desktop();
  const [path, setPath] = useState("");
  if (shell)
    return (
      <button type="button" disabled={busy} onClick={() => void shell.pickPath("folder").then((p) => p && onFolder(p), () => {})}>
        {button}
      </button>
    );
  return (
    <form className="row" onSubmit={(e) => { e.preventDefault(); if (path.trim() && !busy) onFolder(path.trim()); }}>
      <label htmlFor={id}>{label}</label>
      <input id={id} value={path} onChange={(e) => setPath(e.target.value)} autoComplete="off" />
      <button type="submit" disabled={busy || !path.trim()}>
        {button}
      </button>
    </form>
  );
}

type Pending = { kind: "backup"; path: string; check: BackupCheck } | { kind: "earlier"; aside: SetAside };

/**
 * Back up now, to a folder the person chooses; restore a backup after saying exactly what is replaced; and the states
 * a restore moved aside, to go back to or to delete. No schedule yet.
 */
export function Backup() {
  const [state, setState] = useState<BackupState | null>(null);
  const [busy, setBusy] = useState<string | null>(null); // what runs now, in words
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [restored, setRestored] = useState(false);
  const confirmRef = useRef<HTMLDivElement>(null);
  const load = () => api.backupState().then(setState, (e) => setError((e as Error).message));
  useEffect(() => void load(), []);
  useEffect(() => confirmRef.current?.focus(), [pending]);

  const act = async (what: string, fn: () => Promise<unknown>) => {
    setBusy(what);
    setError(null);
    setDone(null);
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };
  const backUp = (path: string) =>
    act("Making a backup…", async () => {
      const b = await api.backup(path);
      setDone(`Backup made: ${bytes(b.size_bytes)}, in ${b.folder}.`);
      await load();
    });
  const check = (path: string) =>
    act("Checking the backup…", async () => {
      setPending({ kind: "backup", path, check: await api.checkBackup(path) });
    });
  const restore = () =>
    act("Restoring. The app pauses for a moment…", async () => {
      const p = pending!;
      setPending(null);
      const r = p.kind === "backup" ? await api.restore(p.path) : await api.goBack(p.aside.name);
      setDone(`Restored the state of ${when(r.restored.created_at)}.${r.moved_aside ? " What you had before is kept below, under Earlier states." : ""}`);
      setRestored(true);
      await load();
    });
  const remove = (name: string) =>
    act("Deleting…", async () => {
      setDeleting(null);
      await api.deleteSetAside(name);
      await load();
    });

  if (!state && !error) return <p className="muted">Loading…</p>;
  return (
    <>
      <section className="card" aria-labelledby="backup">
        <h3 id="backup">Backup</h3>
        <p>
          A backup is a copy of everything the app keeps: your data sets with all their earlier versions, the folders and files it knows, your answers to
          its questions, tags, notes, saved queries and what you pushed to the cloud.
        </p>
        <p className="muted small">
          Not in a backup: your original files (Excel, CSV and the others; keep them where they are), your cloud sign-in, and what only this browser
          remembers (open query tabs, query history).
        </p>
        <p role="note" className="note small">
          A backup can be restored only where the app keeps its data in the same place{state ? <> (<code>{state.home}</code>)</> : null}. So today it is
          not a reliable way to move to a new computer.
        </p>
        <p>
          {state?.last ? (
            <>
              <Badge tone="ok">Last backup</Badge> {when(state.last.at)}, {bytes(state.last.size_bytes)} <span className="muted small">in {state.last.folder}</span>
            </>
          ) : (
            <span className="muted">No backup made yet.</span>
          )}
        </p>
        <FolderField id="backup-to" label="Back up into the folder" button="Back up now…" busy={busy !== null} onFolder={(p) => void backUp(p)} />
        <p className="muted small">The backup is a new folder inside the one you choose, named with today's date.</p>
      </section>

      <section className="card" aria-labelledby="restore">
        <h3 id="restore">Restore</h3>
        <p className="muted small">Choose a backup folder (its name starts with “Resink Catalog backup”). Nothing changes until you confirm.</p>
        <FolderField id="restore-from" label="Backup folder" button="Choose a backup…" busy={busy !== null} onFolder={(p) => void check(p)} />
        {pending && (
          <div className="confirm" role="alertdialog" aria-labelledby="confirm-title" aria-describedby="confirm-text" tabIndex={-1} ref={confirmRef}>
            <h4 id="confirm-title">
              {pending.kind === "backup" ? `Restore the backup of ${when(pending.check.created_at)}?` : `Go back to the state of ${when(pending.aside.replaced_at)}?`}
            </h4>
            <p id="confirm-text">
              {pending.kind === "backup"
                ? `It has ${sets(pending.check.data_sets)}${bytes(pending.check.size_bytes)}. `
                : `It has ${sets(pending.aside.data_sets)}${bytes(pending.aside.size_bytes)}. `}
              This replaces all your data sets, notes, tags, saved queries and folder answers with the ones in it. Changes since then are no longer shown.
              What you have now is not deleted: it is kept under Earlier states, so you can go back. Your original files are not touched.
            </p>
            <div className="row">
              <button className="danger" onClick={() => void restore()}>
                Replace my data
              </button>
              <button className="ghost" onClick={() => setPending(null)}>
                Cancel
              </button>
            </div>
          </div>
        )}
        {busy && (
          <p role="status" className="muted">
            {busy}
          </p>
        )}
        {done && (
          <p role="status">
            <Badge tone="ok">Done</Badge> {done}
            {restored && (
              <>
                {" "}
                <button className="ghost small" onClick={() => window.location.reload()}>
                  Show the restored data
                </button>
              </>
            )}
          </p>
        )}
        <ErrorNote error={error} />

        {state && state.set_aside.length > 0 && (
          <section aria-labelledby="earlier">
            <h4 id="earlier">Earlier states</h4>
            <p className="muted small">What a restore replaced. Kept until you delete it.</p>
            <ul className="plain-list">
              {state.set_aside.map((a) => (
                <li key={a.name} className="row">
                  <span className="grow">
                    Replaced {when(a.replaced_at)} <span className="muted small">· {sets(a.data_sets)}{bytes(a.size_bytes)}</span>
                  </span>
                  {deleting === a.name ? (
                    <>
                      <span className="small">Delete it for good? This cannot be undone.</span>
                      <button className="danger small" onClick={() => void remove(a.name)}>
                        Delete
                      </button>
                      <button className="ghost small" onClick={() => setDeleting(null)}>
                        Keep
                      </button>
                    </>
                  ) : (
                    <>
                      <button className="small" disabled={busy !== null} onClick={() => setPending({ kind: "earlier", aside: a })}>
                        Go back to this
                      </button>
                      <button className="ghost small" disabled={busy !== null} aria-label={`Delete the state replaced ${when(a.replaced_at)}`} onClick={() => setDeleting(a.name)}>
                        Delete…
                      </button>
                    </>
                  )}
                </li>
              ))}
            </ul>
          </section>
        )}
      </section>
    </>
  );
}
