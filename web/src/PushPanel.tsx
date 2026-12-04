import { useCallback, useEffect, useRef, useState } from "react";
import { api, type CloudStatus, type PushState } from "./api";
import { Badge, ErrorNote } from "./components";
import { bytes } from "./format";

const POLL_MS = 700;

/** Sign in, push the table (asking before anything that costs money), show progress and the pushed state. */
export function PushPanel({ name, blockers }: { name: string; blockers: string[] }) {
  const [cloud, setCloud] = useState<CloudStatus | null>(null);
  const [state, setState] = useState<PushState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);
  useEffect(() => () => void (alive.current = false), []);

  const refresh = useCallback(async () => {
    try {
      const [c, s] = await Promise.all([api.cloud(), api.pushState(name)]);
      if (!alive.current) return;
      setCloud(c);
      setState(s);
    } catch (e) {
      if (alive.current) setError((e as Error).message);
    }
  }, [name]);
  useEffect(() => void refresh(), [refresh]);

  const busy = cloud?.login.state === "waiting" || state?.job?.state === "running";
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(t);
  }, [busy, refresh]);

  const run = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      await fn();
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  if (!cloud || !state) return error ? <ErrorNote error={error} /> : <p className="muted">Loading…</p>;
  const job = state.job;
  const login = cloud.login;
  const target = state.targets[0];
  return (
    <div aria-label="Push to Resink cloud" className="push">
      <ErrorNote error={error} />
      {blockers.length > 0 && (
        <p role="note" className="muted">
          This table cannot be pushed yet: {blockers.join(", ")}.
        </p>
      )}

      <h3>Account</h3>
      {cloud.signed_in ? (
        <div className="row">
          <span>
            Signed in as device <code>{cloud.device_id}</code>
            {cloud.target_workspace_id && (
              <>
                , pushes go to workspace <strong>{cloud.workspaces?.find((w) => w.id === cloud.target_workspace_id)?.name ?? cloud.target_workspace_id}</strong>
              </>
            )}
            .
          </span>
          <button onClick={() => void run(() => api.cloudLogout())}>Sign out</button>
        </div>
      ) : (
        <div>
          <p className="muted">Not signed in. {cloud.problem ?? ""}</p>
          {login.state === "waiting" ? (
            <div role="status">
              Waiting for you to finish signing in in the other tab.{" "}
              {login.url && (
                <a href={login.url} target="_blank" rel="noreferrer">
                  Open the sign-in page again
                </a>
              )}
            </div>
          ) : (
            <button
              className="primary"
              onClick={() =>
                void run(async () => {
                  const r = await api.cloudLogin();
                  if (r.url) window.open(r.url, "_blank", "noopener");
                })
              }
            >
              Sign in
            </button>
          )}
          {login.state === "error" && login.error && (
            <p role="alert" className="error">
              {login.error.join(" ")}
            </p>
          )}
        </div>
      )}

      <h3>Push</h3>
      {target ? (
        <p>
          {target.up_to_date ? <Badge tone="ok">up to date</Badge> : <Badge tone="warn">{target.behind === null ? "behind" : `${target.behind} snapshot${target.behind === 1 ? "" : "s"} behind`}</Badge>}{" "}
          Last pushed snapshot <code>{target.last_pushed_snapshot_id ?? "none"}</code> to <code>{target.target}</code> in workspace{" "}
          <code>{target.workspace_id}</code>
          {target.pushed_at ? `, ${new Date(target.pushed_at).toLocaleString()}` : ""}.
        </p>
      ) : (
        <p className="muted">Never pushed.</p>
      )}

      {job?.state === "needs_confirmation" && (
        <div role="alertdialog" aria-label="Confirm the price" className="confirm">
          <p>
            This push goes over your organization's included storage by <strong>{(job.admission?.over_included_bytes ?? 0).toLocaleString()} bytes</strong>
            {job.admission?.estimated_extra_monthly_cost && (
              <>
                ; the estimated extra cost is{" "}
                <strong>
                  {job.admission.estimated_extra_monthly_cost.amount} {job.admission.estimated_extra_monthly_cost.currency}
                </strong>{" "}
                per month
              </>
            )}
            . Nothing has been sent yet.
          </p>
          <div className="row">
            <button className="primary" onClick={() => void run(() => api.pushAnswer(name, true))}>
              Continue and pay
            </button>
            <button onClick={() => void run(() => api.pushAnswer(name, false))}>Cancel the push</button>
          </div>
        </div>
      )}
      {job?.state === "running" && (
        <p role="status">
          Pushing… {job.progress ? `${job.progress.snapshots} of ${job.progress.planned_snapshots} snapshots, ${job.progress.files_uploaded} files, ${bytes(job.progress.bytes_uploaded)} uploaded` : "starting"}
          <progress max={Math.max(1, job.progress?.planned_snapshots ?? 1)} value={job.progress?.snapshots ?? 0} />
        </p>
      )}
      {job?.state === "done" && job.progress && (
        <p role="status">
          {job.progress.snapshots === 0
            ? "Already up to date: nothing was sent."
            : `Pushed ${job.progress.snapshots} snapshot${job.progress.snapshots === 1 ? "" : "s"}: ${job.progress.files_uploaded} files, ${bytes(job.progress.bytes_uploaded)} uploaded.`}
        </p>
      )}
      {job?.state === "error" && job.error && (
        <div role="alert" className="error">
          {job.error.map((l, i) => (
            <p key={i}>{l}</p>
          ))}
        </div>
      )}
      <button
        className="primary"
        disabled={!cloud.signed_in || blockers.length > 0 || job?.state === "running" || job?.state === "needs_confirmation"}
        onClick={() => void run(() => api.push(name))}
      >
        Push this table
      </button>
    </div>
  );
}
