import { useCallback, useEffect, useState } from "react";
import { api, type ImportResult } from "./api";
import { ErrorNote } from "./components";
import { addPlace, useDroppedPaths, type Added } from "./desktop";
import { spreadsheetText, unreadSpreadsheets } from "./attention";
import { partsWords } from "./format";
import { dataChanged } from "./Health";
import { PathChooser } from "./PathChooser";
import { AnswerResults } from "./QuestionPanel";
import { TrySample } from "./SampleCard";

type Folder = Extract<Added, { kind: "folder" }>;

/**
 * The first screen when there is no data yet: one thing to do. A folder is looked at first and imported only when
 * the user confirms; a single file is imported at once. In the desktop app files can also be dropped here.
 * The second choice tries the app with the sample that comes with it. It says where the data is kept, and, when
 * Claude is connected, that what Claude reads goes to Anthropic.
 */
export function Welcome({ go, onSample, notice }: { go: (to: string) => void; onSample?: () => void; notice?: string | null }) {
  const [home, setHome] = useState<string | null>(null);
  const [claude, setClaude] = useState(false);
  useEffect(() => {
    api.backupState().then((b) => setHome(b.home), () => setHome(null));
    api.claude().then((c) => setClaude(c.state === "connected"), () => setClaude(false));
  }, []);
  const [folders, setFolders] = useState<Folder[]>([]);
  const [results, setResults] = useState<ImportResult[]>([]);
  const [imported, setImported] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      dataChanged();
    }
  };
  const add = useCallback(
    (paths: string[], kind?: "folder" | "file") =>
      void run(async () => {
        for (const p of paths) {
          const a = await addPlace(p, kind);
          if (a.kind === "folder") setFolders((f) => [...f.filter((x) => x.path !== a.path), a]);
          else setResults((r) => [...r, ...a.results]);
        }
      }),
    [],
  );
  useDroppedPaths(useCallback((paths: string[]) => add(paths), [add]));

  const files = folders.flatMap((f) => f.files);
  const data = files.filter((s) => s.status !== "skipped");
  const unread = unreadSpreadsheets(files); // named on their own: the person can save them as .xlsx
  const skipped = files.filter((s) => s.status === "skipped" && !unread.includes(s));
  const waitingForImport = folders.length > 0 && !imported;
  return (
    <section className="welcome card" aria-labelledby="welcome-title">
      {notice && <p role="status" className="notice">{notice}</p>}
      <h2 id="welcome-title">Add your files</h2>
      <p>Bring in a folder of Excel, CSV, Parquet or SQLite files, or a single file. Your files stay on this computer; the app reads them and never changes them.</p>
      {!waitingForImport && results.length === 0 && (
        <PathChooser onPath={(p, kind) => add([p], kind)} busy={busy} label="Folder or file on this computer" placeholder="Paste the place of a folder or a file" submit="Add your files" primary />
      )}
      {!waitingForImport && results.length === 0 && <TrySample onAdded={() => onSample?.()} />}
      <p className="muted small where" aria-label="Where your data is">
        {home ? (
          <>
            Your data sets are kept in <code>{home}</code> on this computer. Nothing is uploaded.
          </>
        ) : (
          "Your data sets are kept on this computer. Nothing is uploaded."
        )}
        {claude && " What Claude reads goes to Anthropic."}
      </p>
      <ErrorNote error={error} />
      {waitingForImport && (
        <div aria-label="Files found">
          <p>
            {data.length === 0 ? "No data files here." : `${partsWords(data)} found.`}
            {skipped.length > 0 && ` ${partsWords(skipped)} left aside (not data).`}
            {unread.length > 0 && ` ${spreadsheetText(unread)}`} Nothing is imported until you say so.
          </p>
          <div className="row">
            {data.length > 0 && (
              <button
                className="primary"
                onClick={() =>
                  !busy &&
                  void run(async () => {
                    const all: ImportResult[] = [];
                    for (const f of folders) all.push(...(await api.importFolder(f.path)));
                    setResults((r) => [...r, ...all]);
                    setImported(true);
                  })
                }
                aria-busy={busy || undefined}
              >
                {busy ? "Importing…" : `Import ${partsWords(data)}`}
              </button>
            )}
            <a href="/data/folders" onClick={(e) => { e.preventDefault(); go("/data/folders"); }}>
              Check them first in Folders
            </a>
            {data.length === 0 && <button onClick={() => setFolders([])}>Choose another place</button>}
          </div>
        </div>
      )}
      {results.length > 0 && !waitingForImport && (
        <>
          <AnswerResults results={results} go={go} />
          <button className="primary" onClick={() => go("/data")}>Open your data</button>
        </>
      )}
    </section>
  );
}
