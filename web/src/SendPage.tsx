import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Receipt, type Review, type ReviewItem, type SendItem, type SendJob, type TableSummary } from "./api";
import { Badge, ErrorNote, NotCompleteLine, OutsideLink } from "./components";
import { size, when } from "./cloudWords";

const POLL_MS = 500;
const RENAME = new Set(["table_exists", "name_taken", "history_diverged", "schema_conflict", "local_only", "bad_name"]);
/** Before sending, these ask for another name: a question, not a failure (nothing was sent). */
const ASK_NAME = new Set(["table_exists", "name_taken", "bad_name"]);
/** A table name the cloud takes as it is (the engine checks the same). */
const CLOUD_NAME = /^[A-Za-z_][A-Za-z0-9_]{0,127}$/;

/**
 * Send to cloud: choose data sets, check the review (nothing is sent before Send), follow the transfer (Cancel
 * stops it), then each data set's result and its receipt. The engine words the sentences; this page shows them.
 */
export function SendPage({ search, go }: { search: string; go: (to: string) => void }) {
  const first = new URLSearchParams(search).get("tables")?.split(",").filter(Boolean) ?? [];
  const [all, setAll] = useState<TableSummary[]>([]);
  const [chosen, setChosen] = useState<string[]>(first);
  const [targets, setTargets] = useState<Record<string, string>>({});
  const [review, setReview] = useState<Review | null>(null);
  const [job, setJob] = useState<SendJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const alive = useRef(true);
  useEffect(() => () => void (alive.current = false), []);
  /** The latest review asked for: an answer to an earlier one (quick clicks on the boxes) is dropped. */
  const latest = useRef(0);

  useEffect(() => {
    api.tables().then(setAll, (e) => setError((e as Error).message));
    // a send still running, or one with a result not known yet: Check again stays reachable
    api.sending().then((s) => s.job && (s.job.state === "running" || s.job.items.some((i) => i.state === "unknown")) && setJob(s.job), () => undefined);
  }, []);

  const check = useCallback(async (tables: string[], names: Record<string, string>) => {
    const mine = ++latest.current;
    const current = () => alive.current && mine === latest.current;
    setError(null);
    setReview(null);
    if (!tables.length) {
      setBusy(false);
      return;
    }
    setBusy(true);
    try {
      const r = await api.review(tables, names);
      if (current()) setReview(r);
    } catch (e) {
      if (current()) setError((e as Error).message);
    } finally {
      if (current()) setBusy(false);
    }
  }, []);
  useEffect(() => {
    if (!job) void check(chosen, targets);
  }, [chosen, targets, job, check]);

  const running = job?.state === "running";
  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => api.sending().then((s) => alive.current && s.job && setJob(s.job), () => undefined), POLL_MS);
    return () => clearInterval(t);
  }, [running]);

  const act = async (fn: () => Promise<SendJob>) => {
    setError(null);
    try {
      setJob(await fn());
    } catch (e) {
      setError((e as Error).message);
    }
  };

  if (job) return <Progress job={job} go={go} onCancel={() => void act(api.cancelSend)} onCheck={() => void act(api.checkAgain)} />;
  const toggle = (name: string) => setChosen((c) => (c.includes(name) ? c.filter((x) => x !== name) : [...c, name]));
  return (
    <div className="send">
      <h2>Send to cloud</h2>
      <fieldset className="choices">
        <legend>Data sets</legend>
        {all.map((t) => (
          <label key={t.name} className="choice">
            <input type="checkbox" checked={chosen.includes(t.name)} onChange={() => toggle(t.name)} />
            <span>{t.name}</span>
          </label>
        ))}
      </fieldset>
      <ErrorNote error={error} />
      {busy && <p className="muted">Checking with the cloud…</p>}
      {review && (
        <section aria-label="Review" className="card">
          <p>{review.words.first}</p>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th scope="col">Data set</th>
                  <th scope="col">Version</th>
                  <th scope="col" className="num">Rows</th>
                  <th scope="col" className="num">Size</th>
                  <th scope="col">In the cloud as</th>
                </tr>
              </thead>
              <tbody>
                {review.items.map((i) => (
                  <ItemRow key={i.table} item={i} rename={(to) => setTargets((t) => ({ ...t, [i.table]: to }))} />
                ))}
              </tbody>
            </table>
          </div>
          <p>{review.words.copy}</p>
          <p>{review.words.destination}</p>
          <p>{review.words.limits}</p>
          {review.words.blocked.map((b) => (
            <p key={b} role="alert" className="error">
              {b}
            </p>
          ))}
          {review.items.map((i) => i.state === "send" && i.not_complete && <NotCompleteLine key={`nc-${i.table}`} nc={i.not_complete} go={go} />)}
          <p>
            <Badge tone="ok">{review.words.free}</Badge>
          </p>
          <p className="muted">{review.words.preview}</p>
          <div className="row">
            <button onClick={() => go(chosen.length === 1 ? `/data/${chosen[0]}` : "/data")}>Cancel</button>
            <button className="primary" disabled={!review.can_send} onClick={() => void act(() => api.send(review.review_id))}>
              Send
            </button>
          </div>
        </section>
      )}
    </div>
  );
}

function ItemRow({ item, rename }: { item: ReviewItem; rename: (to: string) => void }) {
  const [to, setTo] = useState(item.suggest ?? `${item.cloud_name}_2`);
  const valid = CLOUD_NAME.test(to.trim());
  const ask = item.state === "refused" && !!item.code && ASK_NAME.has(item.code);
  return (
    <>
      <tr>
        <th scope="row">{item.table}</th>
        <td>{item.version_ms ? `version of ${when(item.version_ms)}` : ""}</td>
        <td className="num">{item.rows === null ? "" : item.rows.toLocaleString("en-GB")}</td>
        <td className="num">{item.state === "send" || item.size_bytes > 0 ? size(item.size_bytes) : ""}</td>
        <td>
          <code>{item.cloud_name}</code>
        </td>
      </tr>
      {item.state !== "send" && (
        <tr className="item-note">
          <td colSpan={5}>
            <div className={item.state === "same" ? "muted" : ask ? "warn-note" : "error"}>
              {item.state === "same" ? "Already in the cloud: nothing to send." : item.reason}
              {item.state === "refused" && item.code && RENAME.has(item.code) && (
                <form
                  className="row"
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (valid) rename(to.trim());
                  }}
                >
                  <label htmlFor={`to-${item.table}`}>Name in the cloud</label>
                  <input
                    id={`to-${item.table}`}
                    value={to}
                    aria-invalid={!valid}
                    onChange={(e) => setTo(e.target.value)}
                  />
                  <button type="submit" disabled={!valid}>
                    Use this name
                  </button>
                </form>
              )}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

const TONE = { sent: "ok", partly: "warn", not_sent: "bad", cancelled: "plain", unknown: "warn", running: "info" } as const;

function Progress({ job, go, onCancel, onCheck }: { job: SendJob; go: (to: string) => void; onCancel: () => void; onCheck: () => void }) {
  const n = job.items.length;
  const index = job.items.findIndex((i) => i.state === "sending");
  const current = index >= 0 ? job.items[index] : null;
  return (
    <div className="send">
      <h2>Send to cloud</h2>
      {job.state === "running" ? (
        <section aria-label="Sending" className="card">
          {current && (
            <>
              {n > 1 && <p className="muted">Data set {index + 1} of {n}: {current.table}</p>}
              <p role="status">
                Sending {current.table}: {size(current.sent_bytes)} of {size(current.total_bytes)}
              </p>
              <progress max={Math.max(1, current.total_bytes)} value={current.sent_bytes} aria-label={`Sending ${current.table}`} />
            </>
          )}
          {job.cancelling ? (
            <p role="status">Stopping…</p>
          ) : (
            <button onClick={onCancel}>Cancel</button>
          )}
        </section>
      ) : (
        <section aria-label="Result" className="card">
          {job.summary.kind === "cancelled" ? (
            <>
              <p role="status" className="plain-note">
                {job.summary.text}
              </p>
              {n > 1 && <p className="muted">Data sets: {job.items.map((i) => i.table).join(", ")}.</p>}
            </>
          ) : (
            <>
              <p role="status">
                <Badge tone={TONE[job.summary.kind]}>{job.summary.text}</Badge>
              </p>
              {job.items.map((i) => (
                <Result key={i.table} item={i} />
              ))}
            </>
          )}
          <div className="row">
            {job.items.some((i) => i.state === "unknown") && (
              <button className="primary" onClick={onCheck}>
                Check again
              </button>
            )}
            <button onClick={() => go("/data")}>Done</button>
          </div>
        </section>
      )}
    </div>
  );
}

function Result({ item }: { item: SendItem }) {
  if (item.state === "sent" && item.receipt) return <ReceiptCard r={item.receipt} tooLate={item.too_late} />;
  return (
    <div className="result">
      <h3>{item.table}</h3>
      <p className={item.state === "unknown" ? "warn-note" : item.state === "cancelled" ? "plain-note" : "error"}>{item.reason}</p>
    </div>
  );
}

function ReceiptCard({ r, tooLate }: { r: Receipt; tooLate: boolean }) {
  const [copied, setCopied] = useState(false);
  const facts = [r.rows !== null ? `Rows: ${r.rows.toLocaleString("en-GB")}.` : "", r.size_bytes !== null ? `Size: ${size(r.size_bytes)}.` : ""].filter(Boolean);
  return (
    <div className="result receipt" aria-label={`Receipt for ${r.table}`}>
      <h3>{r.table}</h3>
      {tooLate && <p className="muted">Too late to cancel: the cloud had already saved this version.</p>}
      <p>
        Sent {r.table} to workspace {r.workspace_name ?? "not known"}
        {r.organisation_name ? `, organisation ${r.organisation_name}` : ""}.
      </p>
      <dl className="facts">
        <div>
          <dt>Name in the cloud</dt>
          <dd>
            <code>{r.cloud_table}</code>
          </dd>
        </div>
        <div>
          <dt>Version here</dt>
          <dd>{when(r.version_ms)}</dd>
        </div>
        {r.cloud_committed_at && (
          <div>
            <dt>Saved in the cloud</dt>
            <dd>{when(r.cloud_committed_at)}</dd>
          </div>
        )}
      </dl>
      {facts.length > 0 && <p>{facts.join(" ")}</p>}
      <div className="copyable">
        <div className="row between">
          <strong>Query</strong>
          <button type="button" onClick={() => navigator.clipboard?.writeText(r.query).then(() => setCopied(true), () => setCopied(false))}>
            {copied ? "Copied" : "Copy"}
          </button>
        </div>
        <pre aria-label="Query">
          <code>{r.query}</code>
        </pre>
      </div>
      {r.query_page_url && <OutsideLink href={r.query_page_url}>Open the query page</OutsideLink>}
      {(r.version_id || r.cloud_snapshot_id) && (
        <details>
          <summary>Details</summary>
          <dl className="facts">
            {r.version_id && (
              <div>
                <dt>Version id here</dt>
                <dd>
                  <code>{r.version_id}</code>
                </dd>
              </div>
            )}
            {r.cloud_snapshot_id && (
              <div>
                <dt>Version id in the cloud</dt>
                <dd>
                  <code>{r.cloud_snapshot_id}</code>
                </dd>
              </div>
            )}
          </dl>
        </details>
      )}
    </div>
  );
}
