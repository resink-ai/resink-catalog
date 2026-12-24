import { useState } from "react";
import { api, type ImportResult, type Source } from "./api";
import { ErrorNote } from "./components";
import { plural } from "./format";
import { dataChanged } from "./Health";
import { AnswerResults } from "./QuestionPanel";

/**
 * The first screen when there is no data yet: one thing to do. A folder is looked at first and imported only when
 * the user confirms; a single file is imported at once. (The engine has no sample data set to offer here.)
 */
export function Welcome({ go }: { go: (to: string) => void }) {
  const [path, setPath] = useState("");
  const [found, setFound] = useState<{ path: string; files: Source[] } | null>(null);
  const [results, setResults] = useState<ImportResult[] | null>(null);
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
    }
  };
  const add = (p: string) =>
    run(async () => {
      try {
        const files = await api.addFolder(p);
        setFound({ path: p, files });
        dataChanged();
      } catch (e) {
        if (!/not a folder/i.test((e as Error).message)) throw e;
        setResults(await api.importFile(p)); // a single file: nothing to choose from, so it is imported
        dataChanged();
      }
    });
  const data = found ? found.files.filter((s) => s.status !== "skipped") : [];
  const skipped = found ? found.files.length - data.length : 0;
  return (
    <section className="welcome card" aria-labelledby="welcome-title">
      <h2 id="welcome-title">Add your files</h2>
      <p>Bring in a folder of CSV, Parquet or SQLite files, or a single file. Your files stay on this computer; the app reads them and never changes them.</p>
      {!found && !results && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (path.trim()) void add(path.trim());
          }}
        >
          <label htmlFor="welcome-path">Folder or file on this computer</label>
          <div className="row">
            <input id="welcome-path" value={path} onChange={(e) => setPath(e.target.value)} placeholder="Paste the place of a folder or a file" autoComplete="off" />
            <button type="submit" className="primary" disabled={busy || !path.trim()}>
              {busy ? "Looking…" : "Add your files"}
            </button>
          </div>
        </form>
      )}
      <ErrorNote error={error} />
      {found && !results && (
        <div aria-label="Files found">
          <p>
            {data.length === 0 ? "No data files in this folder." : `${plural(data.length, "file")} found.`}
            {skipped > 0 && ` ${plural(skipped, "file")} left aside (not data).`} Nothing is imported until you say so.
          </p>
          <div className="row">
            {data.length > 0 && (
              <button className="primary" disabled={busy} onClick={() => void run(async () => { setResults(await api.importFolder(found.path)); dataChanged(); })}>
                {busy ? "Importing…" : `Import ${plural(data.length, "file")}`}
              </button>
            )}
            <a href="/data/folders" onClick={(e) => { e.preventDefault(); go("/data/folders"); }}>
              Check them first in Folders
            </a>
            {data.length === 0 && (
              <button onClick={() => { setFound(null); setPath(""); }}>Choose another place</button>
            )}
          </div>
        </div>
      )}
      {results && (
        <>
          <AnswerResults results={results} go={go} />
          <button className="primary" onClick={() => go("/data")}>Open your data</button>
        </>
      )}
    </section>
  );
}
