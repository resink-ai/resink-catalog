import { useEffect, useState } from "react";
import { api, type ImportResult, type Question, type Source } from "./api";
import { Badge, ErrorNote, ErrorText } from "./components";
import { bookLines, plural, sourceName } from "./format";
import { dataChanged } from "./Health";
import { splitName } from "./TablesView";

/** Where a waiting file's question is answered. */
export const questionLink = (id: number) => `/data/question/${id}`;

const OUTCOME: Record<string, string> = { created: "imported as a new data set", updated: "imported", unchanged: "already up to date", waiting: "waits for your answer", error: "could not be imported", skipped: "left aside", kept: "not imported: the data set is kept as it was, as you answered" };

/** What the answer did: each file it imported, its rows, and what the engine says it left out or changed. */
export function AnswerResults({ results, go }: { results: ImportResult[]; go: (to: string) => void }) {
  return (
    <section aria-label="What happened" className="card">
      <h3>What happened</h3>
      {bookLines(results).map((line) => (
        <p key={line}>{line}</p>
      ))}
      <ul className="results">
        {results.map((r, i) => (
          <li key={`${r.source_id}-${r.member ?? ""}-${r.table}-${i}`}>
            <Badge tone={r.outcome === "error" ? "bad" : r.outcome === "waiting" ? "warn" : r.outcome === "skipped" ? "plain" : "ok"}>{sourceName(r.path, r.member)}</Badge>{" "}
            {OUTCOME[r.outcome] ?? r.outcome}
            {r.rows !== null && r.outcome !== "error" && r.outcome !== "waiting" && r.outcome !== "skipped" ? `: ${plural(r.rows, "row")}` : ""}
            {r.table && r.outcome !== "error" && r.outcome !== "waiting" && r.outcome !== "skipped" && (
              <>
                {" "}
                into{" "}
                <a href={`/data/${r.table}`} onClick={(e) => { e.preventDefault(); go(`/data/${r.table}`); }}>
                  {splitName(r.table).short}
                </a>
              </>
            )}
            {r.error && (
              <div className="muted small">
                <ErrorText text={r.error} />
              </div>
            )}
            {r.outcome === "waiting" && (
              <div>
                <a href={questionLink(r.source_id)} onClick={(e) => { e.preventDefault(); go(questionLink(r.source_id)); }}>
                  Answer its question
                </a>
              </div>
            )}
            {(r.notes ?? []).length > 0 && (
              <ul className="small">
                {r.notes!.map((n) => (
                  <li key={n}>{n}</li>
                ))}
              </ul>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

/**
 * The engine's question about one file, as its own panel: what it found, examples from the file, the choices (each
 * label says what it does), and the engine's recommendation and reason as given. Nothing is chosen for the user
 * when nothing is recommended.
 */
export function QuestionForm({ source, question, onAnswered }: { source: Source; question: Question; onAnswered: (r: ImportResult[]) => void }) {
  const [choice, setChoice] = useState<string>(question.recommended ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const name = sourceName(source.path, source.member);
  return (
    <form
      className="question-panel card"
      aria-label={`Question about ${name}`}
      onSubmit={(e) => {
        e.preventDefault();
        if (!choice) return;
        setBusy(true);
        setError(null);
        api.answer(source.id, choice).then(
          (r) => {
            dataChanged();
            onAnswered(r);
          },
          (err) => {
            setError((err as Error).message);
            setBusy(false);
          },
        );
      }}
    >
      <p className="question-text">{question.text}</p>
      {question.examples.length > 0 && (
        <>
          <h3 id={`ex-${source.id}`}>From the file</h3>
          <ul className="examples" aria-labelledby={`ex-${source.id}`}>
            {question.examples.map((x) => (
              <li key={x}>
                <code>{x}</code>
              </li>
            ))}
          </ul>
        </>
      )}
      <fieldset className="choices">
        <legend>Your answer</legend>
        {question.choices.map((c) => (
          <label key={c.id} className="choice">
            <input type="radio" name={`answer-${source.id}`} value={c.id} checked={choice === c.id} onChange={() => setChoice(c.id)} disabled={busy} />
            <span>
              <strong>{c.label}</strong>
              {c.id === question.recommended && <span className="small"> (recommended)</span>}
              {question.for_export?.includes(c.id) && <span className="muted small">Holds for every file of this export, from now on.</span>}
            </span>
          </label>
        ))}
      </fieldset>
      {question.recommended ? (
        <p className="muted small">Recommended because {question.why}.</p>
      ) : (
        <p className="muted small">No choice is recommended: {question.why}.</p>
      )}
      <ErrorNote error={error} />
      <div className="row">
        <button type="submit" className="primary" disabled={!choice || busy}>
          {busy ? "Importing…" : "Use this answer"}
        </button>
        <span className="muted small">The file is imported with your answer.</span>
      </div>
    </form>
  );
}

/** `/data/question/<id>`: one waiting file's question, then what the answer did. */
export function QuestionPage({ id, go }: { id: number; go: (to: string) => void }) {
  const [source, setSource] = useState<Source | null | undefined>(undefined);
  const [results, setResults] = useState<ImportResult[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.sources().then((all) => setSource(all.find((s) => s.id === id) ?? null), (e) => setError((e as Error).message));
  }, [id]);
  const back = (
    <nav aria-label="Where this is" className="crumbs">
      <a href="/data/folders" onClick={(e) => { e.preventDefault(); go("/data/folders"); }}>Folders</a> <span aria-hidden="true">›</span>{" "}
      <span>{source ? sourceName(source.path, source.member) : "Question"}</span>
    </nav>
  );
  if (error) return <ErrorNote error={error} />;
  if (source === undefined) return <p className="muted">Loading…</p>;
  return (
    <div className="question-page">
      {back}
      <div className="obj-head">
        <h2>{source ? `A question about ${sourceName(source.path, source.member)}` : "This file is not known"}</h2>
        {source?.status === "waiting" && !results && <Badge tone="warn">Waiting for you</Badge>}
      </div>
      {source && source.target_table && <p className="muted">It goes into {splitName(source.target_table).short}. The other files are not held up.</p>}
      {results ? (
        <AnswerResults results={results} go={go} />
      ) : source?.status === "waiting" && source.question ? (
        <QuestionForm source={source} question={source.question} onAnswered={setResults} />
      ) : (
        <p>
          {source ? "This file is not waiting for an answer any more." : "No file with this number."}{" "}
          <a href="/data/folders" onClick={(e) => { e.preventDefault(); go("/data/folders"); }}>Open Folders</a>
        </p>
      )}
    </div>
  );
}
