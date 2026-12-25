import { useCallback, useEffect, useRef, useState } from "react";
import { api, changedTypes, TYPE_NAMES, type ImportResult, type Preview, type Question, type Replacement, type Root, type Source } from "./api";
import { Badge, DataTable, ErrorNote, ErrorText, statusTone, statusWords, typeWords } from "./components";
import { bookLines, fileName, isWorkbook, memberWords, partsWords, plural, sourceName } from "./format";
import { addPlace, useDroppedPaths } from "./desktop";
import { dataChanged } from "./Health";
import { spreadsheetText, unreadSpreadsheets } from "./attention";
import { PathChooser } from "./PathChooser";
import { TrySample } from "./SampleCard";

/** `?source=ID` (from a link on Home) marks that file and scrolls to it. */
/**
 * The rows of a folder's table, in order: a whole file (CSV, Parquet) is one entry; a workbook's sheets (or a
 * database's tables) are one entry together, the file's own row with its parts under it.
 */
export function entries(sources: Source[]): { path: string; part: boolean; rows: Source[] }[] {
  const out: { path: string; part: boolean; rows: Source[] }[] = [];
  const files = new Map<string, Source[]>();
  for (const s of sources) {
    if (!s.member) out.push({ path: s.path, part: false, rows: [s] });
    else if (files.has(s.path)) files.get(s.path)!.push(s);
    else {
      const rows = [s];
      files.set(s.path, rows);
      out.push({ path: s.path, part: true, rows });
    }
  }
  return out;
}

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
  const [loaded, setLoaded] = useState(false);
  const [sampleHere, setSampleHere] = useState(true); // the plain link below the list shows only without a sample
  // imports that replace rows of a data set wait here for Replace or Cancel; new data sets and added months do not
  const [confirm, setConfirm] = useState<{ replaces: Replacement[]; run: () => Promise<ImportResult[]> } | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [r, s, sample] = await Promise.all([api.roots(), api.sources(), api.sampleState().catch(() => ({ present: true }) as const)]);
      setRoots(r);
      setSources(s);
      setSampleHere(sample.present);
      setLoaded(true);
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
    const skipped = results.filter((r) => r.outcome === "skipped");
    const kept = results.filter((r) => r.outcome === "kept");
    const same = results.filter((r) => r.outcome === "unchanged");
    const changed = results.flatMap((r) => (r.notes ?? []).map((n) => `${r.table}: ${n}`));
    const books = bookLines(results);
    const imported = results.length - failed.length - waiting.length - skipped.length - kept.length - same.length;
    // the same content again is no import and no failure: say only that, once
    const head =
      same.length === results.length
        ? "Already up to date"
        : `${imported} imported, ${failed.length} failed` + (same.length ? `, ${same.length} already up to date` : "");
    setNotice(
      head +
        (kept.length ? `, ${kept.length} kept as ${kept.length === 1 ? "it was" : "they were"}` : "") +
        (waiting.length ? `, ${waiting.length} waiting for your answer (below)` : "") +
        (skipped.length ? `, ${skipped.length} left aside` : "") +
        "." +
        (books.length ? `\n${books.join("\n")}` : "") +
        (changed.length ? `\n${changed.join("\n")}` : ""),
    );
    // the engine's sentence names the file; each error is its own paragraph, its engine words under Details
    setError(failed.length ? failed.map((f) => (f.error?.includes(fileName(f.path)) ? f.error : `${sourceName(f.path, f.member)}: ${f.error}`)).join("\n\n") : null);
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

  const importChecked = (of: Parameters<typeof api.replacements>[0], run: () => Promise<ImportResult[]>) =>
    void guard(async () => {
      setConfirm(null);
      const replaces = await api.replacements(of);
      if (replaces.length) setConfirm({ replaces, run });
      else summarize(await run());
    });
  const replace = (run: () => Promise<ImportResult[]>) =>
    void guard(async () => {
      setConfirm(null);
      summarize(await run());
    });

  // a folder is looked at (nothing imported until confirmed); a file is imported at once
  const addPaths = (paths: string[], kind?: "folder" | "file") =>
    void guard(async () => {
      const found: string[] = [];
      const imported: ImportResult[] = [];
      const held: { files: string[]; replaces: Replacement[] } = { files: [], replaces: [] };
      // a file that would replace rows of a data set waits for Replace or Cancel; a new or unchanged one does not
      const hold = async (file: string) => {
        const r = await api.replacements({ file });
        if (r.length) {
          held.files.push(file);
          held.replaces.push(...r);
        }
        return r.length > 0;
      };
      for (const p of paths) {
        const a = await addPlace(p, kind, hold);
        if (a.kind === "folder") {
          const unread = unreadSpreadsheets(a.files);
          const skipped = a.files.filter((s) => s.status === "skipped" && !unread.includes(s));
          const data = a.files.filter((s) => s.status !== "skipped");
          const sheets = spreadsheetText(unread)?.replace(/\.$/, "");
          found.push(`${partsWords(data)} found${skipped.length ? `, ${partsWords(skipped)} left aside (see why below)` : ""}${sheets ? `. ${sheets}` : ""}`);
        } else imported.push(...a.results);
      }
      if (imported.length) summarize(imported);
      if (held.files.length)
        setConfirm({
          replaces: held.replaces,
          run: async () => {
            const out: ImportResult[] = [];
            for (const f of held.files) out.push(...(await api.importFile(f)));
            return out;
          },
        });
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
      {confirm && (
        <section role="alertdialog" aria-label="Replace data" className="card warn-note">
          {confirm.replaces.map((r) => (
            <p key={`${r.source_id}-${r.path}-${r.member}`}>
              {sourceName(r.path, r.member)} replaces the {plural(r.rows, "row")} of {r.table}. The earlier version is kept.
            </p>
          ))}
          <div className="row">
            <button className="primary" disabled={busy} onClick={() => replace(confirm.run)}>
              Replace
            </button>
            <button disabled={busy} onClick={() => setConfirm(null)}>
              Cancel
            </button>
          </div>
        </section>
      )}
      {!loaded && !error && <p className="muted">Loading…</p>}
      {loaded && roots.length === 0 && <p className="muted">No folders added yet. Add a folder of Excel, CSV, Parquet or SQLite files.</p>}
      {roots.map((root) => {
        const all = sources.filter((s) => inFolder(s, root));
        const mine = all.filter((s) => s.status !== "skipped");
        const aside = all.filter((s) => s.status === "skipped"); // skipped for a known reason: information, listed below
        const pending = mine.filter((s) => ["proposed", "changed", "error"].includes(s.status));
        const waiting = mine.filter((s) => s.status === "waiting" && s.question);
        const asideOf = (path: string) => aside.filter((s) => s.path === path).length;
        /** One source's row; `part` is a sheet (or a database's table) shown under its file's own heading row. */
        const row = (s: Source, part: boolean) => (
          <tr
            key={s.id}
            className={s.id === focus ? "focused" : undefined}
            aria-current={s.id === focus ? "location" : undefined}
            ref={s.id === focus ? (el) => el?.scrollIntoView?.({ block: "center" }) : undefined}
          >
            <td>
              {part ? (
                <span className="part">{memberWords(s.member ?? "")}</span>
              ) : (
                <>
                  {s.path.slice(root.path.length + 1)}
                  {s.member && <span className="muted"> › {s.member}</span>}
                </>
              )}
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
                s.error && (
                  <div className="muted small">
                    <ErrorText text={s.error} />
                  </div>
                )
              )}
            </td>
            <td>
              {s.status === "imported" && s.changed_since_import && (
                <button
                  disabled={busy}
                  onClick={() => importChecked({ source_ids: [s.id] }, () => api.importSource(s.id))}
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
        );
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
                    {partsWords(waiting)} {waiting.length === 1 ? "waits" : "wait"} for your answer before importing; the
                    others are not held up. Choose an answer in the Status column.
                  </div>
                )}
              </div>
              {pending.length > 0 && (
                <button className="primary" disabled={busy} onClick={() => importChecked({ root: root.path }, () => api.importFolder(root.path))}>
                  Import {partsWords(pending)}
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
                {entries(mine).map((g) =>
                  g.part ? (
                    <tbody key={g.path} className="book">
                      <tr>
                        <th scope="rowgroup" colSpan={5}>
                          {g.path.slice(root.path.length + 1)}{" "}
                          <span className="muted small">
                            {isWorkbook(g.path) ? "workbook" : "database"} · {partsWords(g.rows)}
                            {asideOf(g.path) > 0 && `, ${asideOf(g.path)} not imported (see below)`}
                          </span>
                        </th>
                      </tr>
                      {g.rows.map((s) => row(s, true))}
                    </tbody>
                  ) : (
                    <tbody key={g.path}>{g.rows.map((s) => row(s, false))}</tbody>
                  ),
                )}
              </table>
            </div>
            {aside.length > 0 && (
              <details className="not-imported" open={aside.some((s) => s.id === focus) || undefined}>
                <summary>
                  Not imported: {aside.length}, and why
                </summary>
                <ul aria-label={`Not imported from ${root.name}`}>
                  {entries(aside).map((g) =>
                    g.part ? (
                      <li key={g.path}>
                        <code>{g.path.slice(root.path.length + 1)}</code>
                        <ul aria-label={`Not imported from ${fileName(g.path)}`}>
                          {g.rows.map((s) => (
                            <li key={s.id} className={s.id === focus ? "focused" : undefined}>
                              {isWorkbook(s.path) ? "Sheet" : "Table"} {memberWords(s.member ?? "")}
                              {s.error && <span className="muted small">: <ErrorText text={s.error} /></span>}
                            </li>
                          ))}
                        </ul>
                      </li>
                    ) : (
                      g.rows.map((s) => (
                        <li key={s.id} className={s.id === focus ? "focused" : undefined}>
                          <code>{s.path.slice(root.path.length + 1)}</code>
                          {s.error && <span className="muted small">: <ErrorText text={s.error} /></span>}
                        </li>
                      ))
                    ),
                  )}
                </ul>
              </details>
            )}
            {mine.filter((s) => s.id === open).map((s) => (
              <SourceReview key={s.id} source={s} onDone={(r) => { setOpen(null); summarize(r); void refresh(); }} onCancel={() => setOpen(null)} />
            ))}
          </section>
        );
      })}
      {loaded && !sampleHere && <TrySample plain onAdded={() => go("/")} />}
    </div>
  );
}

/** A waiting file's question, its choices as buttons, the recommended one marked. Answering imports the file. */
export function AnswerQuestion({ source, question, disabled, onAnswer }: { source: Source; question: Question; disabled: boolean; onAnswer: (choice: string) => void }) {
  return (
    <div role="group" aria-label={`Question about ${sourceName(source.path, source.member)}`} className="question">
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

/** What importing the file does to its data set, said before the import: new, replaced (the earlier version kept) or added to. */
export function intoWords(into: NonNullable<Preview["into"]>, rows: number | undefined): string {
  const n = rows === undefined ? "the file's rows" : rows.toLocaleString();
  if (!into.exists) return `New data set ${into.table}`;
  if (into.mode === "append") return `Adds ${rows === undefined ? n : plural(rows, "row")} to ${into.table}, which has ${into.rows.toLocaleString()}.`;
  if (into.rows === 0) return `Fills ${into.table}, which has no rows, with ${n}.`;
  return `Replaces the ${plural(into.rows, "row")} of ${into.table} with ${n}. The earlier version is kept.`;
}

/** Type changes stay in the panel until Import: Cancel (or Close) throws them away. */
export function SourceReview({ source, onDone, onCancel }: { source: Source; onDone: (r: ImportResult[]) => void; onCancel?: () => void }) {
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
      setPreview(await api.preview(source.id, changedTypes(preview.columns.map((c) => ({ ...c, type: next[c.name] ?? c.type })))));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="review" role="region" aria-label={`Review ${fileName(source.path)}${source.member ? ` ${source.member}` : ""}`}>
      {preview.into && <p className="into"><strong>{intoWords(preview.into, preview.total_rows)}</strong></p>}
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
        {onCancel && (
          <button onClick={onCancel} disabled={busy}>
            Cancel
          </button>
        )}
        {Object.keys(changes).length > 0 && <span className="muted">with {plural(Object.keys(changes).length, "column")} changed</span>}
      </div>
    </div>
  );
}
