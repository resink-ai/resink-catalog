import { useCallback, useEffect, useRef, useState } from "react";
import { api, changedTypes, TYPE_NAMES, type ImportResult, type Preview, type Question, type Root, type Source } from "./api";
import { Badge, DataTable, ErrorNote, statusTone, statusWords, typeWords } from "./components";
import { fileName, plural } from "./format";
import { addPlace, useDroppedPaths } from "./desktop";
import { dataChanged } from "./Health";
import { PathChooser } from "./PathChooser";

/** `?source=ID` (from a link on Home) marks that file and scrolls to it. */
/** A file belongs to the folder it was found in: "/d/reports2/a.csv" is not in the folder "/d/reports". */
export function inFolder(s: Pick<Source, "path" | "root_id">, root: Pick<Root, "id" | "path">): boolean {
  if (s.root_id != null) return s.root_id === root.id;
  const base = root.path.replace(/[\\/]+$/, "");
  return s.path.length > base.length && s.path.startsWith(base) && "/\\".includes(s.path[base.length]);
}

export function FoldersView({ go, search = "" }: { go: (to: string) => void; search?: string }) {
  const focus = Number(new URLSearchParams(search).get("source")) || null;
  const [roots, setRoots] = useState<Root[]>([]);
  const [sources, setSources] = useState<Source[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [r, s] = await Promise.all([api.roots(), api.sources()]);
      setRoots(r);
      setSources(s);
      dataChanged();
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);
  useEffect(() => {
    void refresh();
  }, [refresh]);

  const summarize = (results: ImportResult[]) => {
    const failed = results.filter((r) => r.outcome === "error");
    const waiting = results.filter((r) => r.outcome === "waiting");
    const changed = results.flatMap((r) => (r.notes ?? []).map((n) => `${r.table}: ${n}`));
    setNotice(
      `${results.length - failed.length - waiting.length} imported, ${failed.length} failed` +
        (waiting.length ? `, ${waiting.length} waiting for your answer (below)` : "") +
        "." +
        (changed.length ? `\n${changed.join("\n")}` : ""),
    );
    setError(failed.length ? failed.map((f) => `${fileName(f.path)}: ${f.error}`).join("\n") : null);
  };

  const guard = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await fn();
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  // a folder is looked at (nothing imported until confirmed); a file is imported at once
  const addPaths = (paths: string[], kind?: "folder" | "file") =>
    void guard(async () => {
      const found: string[] = [];
      const imported: ImportResult[] = [];
      for (const p of paths) {
        const a = await addPlace(p, kind);
        if (a.kind === "folder") {
          const skipped = a.files.filter((s) => s.status === "skipped").length;
          found.push(`${plural(a.files.length - skipped, "file")} found${skipped ? `, ${skipped} skipped (not data)` : ""}`);
        } else imported.push(...a.results);
      }
      if (imported.length) summarize(imported);
      if (found.length) setNotice((n) => `${found.join("; ")}. Nothing is imported until you confirm.${imported.length && n ? `\n${n}` : ""}`);
    });
  const addRef = useRef(addPaths);
  addRef.current = addPaths;
  useDroppedPaths(useCallback((paths: string[]) => addRef.current(paths), []));

  return (
    <div>
      <h2>Folders</h2>
      <PathChooser onPath={(p, kind) => addPaths([p], kind)} busy={busy} label="Folder on this computer" placeholder="/home/me/exports" submit="Find files" />
      {notice && <p role="status" className="notice" style={{ whiteSpace: "pre-line" }}>{notice}</p>}
      <ErrorNote error={error} />
      {roots.length === 0 && <p className="muted">No folders added yet.</p>}
      {roots.map((root) => {
        const all = sources.filter((s) => inFolder(s, root));
        const mine = all.filter((s) => s.status !== "skipped");
        const aside = all.filter((s) => s.status === "skipped"); // skipped for a known reason: information, listed below
        const pending = mine.filter((s) => ["proposed", "changed", "error"].includes(s.status)).length;
        const waiting = mine.filter((s) => s.status === "waiting" && s.question);
        return (
          <section key={root.id} aria-label={root.path} className="card">
            <header className="row between">
              <div>
                <strong>{root.name}</strong> <span className="muted">{root.path}</span>
                <div className="muted">{Object.entries(root.counts).map(([k, v]) => `${v} ${statusWords(k).toLowerCase()}`).join(" · ")}</div>
                {mine.some((s) => s.status === "clash") && (
                  <div role="note" className="warn-note">
                    Some files want the same data set name. They are not imported until you choose a name for each.
                  </div>
                )}
                {waiting.length > 0 && (
                  <div role="note" className="warn-note">
                    {waiting.length === 1 ? "1 file waits" : `${waiting.length} files wait`} for your answer before
                    importing; the other files are not held up. Choose an answer in the Status column.
                  </div>
                )}
              </div>
              {pending > 0 && (
                <button className="primary" disabled={busy} onClick={() => void guard(async () => summarize(await api.importFolder(root.path)))}>
                  Import {plural(pending, "file")}
                </button>
              )}
            </header>
            <div className="table-wrap">
              <table>
                <caption className="sr-only">Files in {root.name}</caption>
                <thead>
                  <tr>
                    <th scope="col">File</th>
                    <th scope="col">Data set</th>
                    <th scope="col">Each new file</th>
                    <th scope="col">Status</th>
                    <th scope="col"><span className="sr-only">Actions</span></th>
                  </tr>
                </thead>
                <tbody>
                  {mine.map((s) => (
                    <tr
                      key={s.id}
                      className={s.id === focus ? "focused" : undefined}
                      aria-current={s.id === focus ? "location" : undefined}
                      ref={s.id === focus ? (el) => el?.scrollIntoView?.({ block: "center" }) : undefined}
                    >
                      <td>
                        {s.path.slice(root.path.length + 1)}
                        {s.member && <span className="muted"> › {s.member}</span>}
                      </td>
                      <td>
                        {s.status === "imported" ? (
                          <a href={`/data/${s.target_table}`} onClick={(e) => { e.preventDefault(); go(`/data/${s.target_table}`); }}>{s.target_table}</a>
                        ) : s.status === "clash" ? (
                          <ChooseName source={s} onDone={() => void refresh()} />
                        ) : (
                          s.target_table
                        )}
                      </td>
                      <td>{s.status === "skipped" ? "" : s.mode === "append" ? "adds its rows (a repeated export)" : "replaces the data"}</td>
                      <td>
                        <Badge tone={statusTone(s.status)}>{statusWords(s.status)}</Badge>
                        {s.changed_since_import && <Badge tone="warn">Changed since import</Badge>}
                        {s.repeats_unchecked && (
                          <div className="muted small">
                            Repeats are not checked for this export: {s.repeats_unchecked}.{" "}
                            <button disabled={busy} onClick={() => void guard(async () => summarize(await api.answer(s.id, "recheck")))}>
                              Check repeats again
                            </button>
                          </div>
                        )}
                        {s.columns_remembered && s.columns_remembered.length > 0 && (
                          <div className="muted small">
                            Columns matched for this export: {s.columns_remembered.join("; ")}.{" "}
                            <button disabled={busy} onClick={() => void guard(async () => summarize(await api.answer(s.id, "recheck_columns")))}>
                              Check columns again
                            </button>
                          </div>
                        )}
                        {s.status === "waiting" && s.question ? (
                          <AnswerQuestion source={s} question={s.question} disabled={busy} onAnswer={(choice) => void guard(async () => summarize(await api.answer(s.id, choice)))} />
                        ) : (
                          s.error && <div className="muted small">{s.error}</div>
                        )}
                      </td>
                      <td>
                        {s.status === "imported" && s.changed_since_import && (
                          <button
                            disabled={busy}
                            onClick={() => void guard(async () => summarize(await api.importSource(s.id)))}
                            aria-label={`Import ${fileName(s.path)} again`}
                          >
                            Import again
                          </button>
                        )}
                        {s.status === "dropped" && (
                          <>
                            <button
                              disabled={busy}
                              onClick={() => void guard(async () => summarize(await api.importSource(s.id)))}
                              aria-label={`Import ${s.target_table} again`}
                            >
                              Import again
                            </button>{" "}
                            <button
                              disabled={busy}
                              onClick={() => void guard(async () => { await api.forgetSource(s.id); setNotice(`Stopped tracking ${s.member ? s.member + " of " : ""}${fileName(s.path)}.`); })}
                              aria-label={`Forget ${s.member ? s.member + " of " : ""}${fileName(s.path)}`}
                            >
                              Forget
                            </button>
                          </>
                        )}
                        {s.status !== "skipped" && s.status !== "dropped" && s.status !== "forgotten" && (
                          <button onClick={() => setOpen(open === s.id ? null : s.id)} aria-expanded={open === s.id}>
                            {open === s.id ? "Close" : "Review"}
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {aside.length > 0 && (
              <details className="not-imported" open={aside.some((s) => s.id === focus) || undefined}>
                <summary>
                  Not imported: {aside.length}, and why
                </summary>
                <ul aria-label={`Not imported from ${root.name}`}>
                  {aside.map((s) => (
                    <li key={s.id} className={s.id === focus ? "focused" : undefined}>
                      <code>{s.path.slice(root.path.length + 1)}</code>
                      {s.member && <span className="muted"> › {s.member}</span>}
                      {s.error && <span className="muted small">: {s.error}</span>}
                    </li>
                  ))}
                </ul>
              </details>
            )}
            {mine.filter((s) => s.id === open).map((s) => (
              <SourceReview key={s.id} source={s} onDone={(r) => { setOpen(null); summarize(r); void refresh(); }} />
            ))}
          </section>
        );
      })}
    </div>
  );
}

/** A waiting file's question, its choices as buttons, the recommended one marked. Answering imports the file. */
export function AnswerQuestion({ source, question, disabled, onAnswer }: { source: Source; question: Question; disabled: boolean; onAnswer: (choice: string) => void }) {
  return (
    <div role="group" aria-label={`Question about ${fileName(source.path)}`} className="question">
      <p className="small">{question.text}</p>
      <div className="row">
        {question.choices.map((c) => (
          <button key={c.id} disabled={disabled} className={c.id === question.recommended ? "primary" : undefined} onClick={() => onAnswer(c.id)}>
            {c.label}
            {c.id === question.recommended ? " (recommended)" : ""}
          </button>
        ))}
      </div>
      {question.recommended ? (
        <p className="muted small">Recommended because {question.why}.</p>
      ) : (
        <p className="muted small">No choice is recommended: {question.why}.</p>
      )}
    </div>
  );
}

/** A file whose table name another file wants too: the user chooses its name; nothing is renamed for them. */
export function ChooseName({ source, onDone }: { source: Source; onDone: () => void }) {
  const [name, setName] = useState(source.target_table);
  const [error, setError] = useState<string | null>(null);
  return (
    <form
      className="row"
      onSubmit={(e) => {
        e.preventDefault();
        api.setTable(source.id, name.trim()).then(onDone, (err) => setError((err as Error).message));
      }}
    >
      <label className="sr-only" htmlFor={`table-${source.id}`}>Data set name for {fileName(source.path)}{source.member ? ` ${source.member}` : ""}</label>
      <input id={`table-${source.id}`} value={name} onChange={(e) => setName(e.target.value)} />
      <button type="submit" disabled={!name.trim() || name.trim() === source.target_table}>
        Use this name
      </button>
      <ErrorNote error={error} />
    </form>
  );
}

export function SourceReview({ source, onDone }: { source: Source; onDone: (r: ImportResult[]) => void }) {
  const [preview, setPreview] = useState<Preview | null>(null);
  const [types, setTypes] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.preview(source.id).then((p) => { setPreview(p); setTypes(Object.fromEntries(p.columns.map((c) => [c.name, c.type]))); }).catch((e) => setError(e.message));
  }, [source.id]);

  if (error) return <ErrorNote error={error} />;
  if (!preview) return <p className="muted">Reading the file…</p>;
  const columns = preview.columns.map((c) => ({ ...c, type: types[c.name] ?? c.type }));
  const rows = preview.rows.map((r) => preview.columns.map((c) => r[c.name]));
  const changes = changedTypes(columns);

  const doImport = async () => {
    setBusy(true);
    try {
      onDone(await api.importSource(source.id, changes));
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };
  // Import waits until the preview has been read again: the server reads one file at a time.
  const refreshPreview = async (next: Record<string, string>) => {
    setTypes(next);
    setBusy(true);
    try {
      await api.setTypes(source.id, changedTypes(preview.columns.map((c) => ({ ...c, type: next[c.name] ?? c.type }))));
      setPreview(await api.preview(source.id));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="review" role="region" aria-label={`Review ${fileName(source.path)}${source.member ? ` ${source.member}` : ""}`}>
      <h3>What each column holds</h3>
      <p className="muted">{preview.total_rows ?? "?"} rows. The app guessed what each column holds; change any that are wrong.</p>
      <ErrorNote error={preview.error} />
      {preview.question && (
        <p role="note" className="warn-note">
          This file waits for your answer (see its Status): {preview.question.text} The preview shows it as read before you answer.
        </p>
      )}
      {(preview.notes ?? []).map((n) => (
        <p key={n} role="note" className="muted small">{n}</p>
      ))}
      <div className="types">
        {columns.map((c) => (
          <label key={c.name}>
            <span>{c.name}</span>
            <select value={c.type} onChange={(e) => void refreshPreview({ ...types, [c.name]: e.target.value })} aria-label={`Type of ${c.name}`}>
              {[...(TYPE_NAMES as readonly string[]).includes(c.inferred) ? [] : [c.inferred], ...TYPE_NAMES].map((t) => (
                <option key={t} value={t}>
                  {typeWords(t)}
                </option>
              ))}
            </select>
            {c.type !== c.inferred && <span className="muted small">guessed {typeWords(c.inferred)}</span>}
          </label>
        ))}
      </div>
      <DataTable caption="Preview" columns={preview.columns.map((c) => c.name)} types={preview.columns.map((c) => c.type)} rows={rows} />
      <div className="row">
        <button className="primary" onClick={() => void doImport()} disabled={busy}>
          Import this file
        </button>
        {Object.keys(changes).length > 0 && <span className="muted">with {plural(Object.keys(changes).length, "column")} changed</span>}
      </div>
    </div>
  );
}
