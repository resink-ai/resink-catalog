import { useEffect, useState } from "react";
import { api, type CloudStatus, type PushState } from "./api";
import { ErrorNote } from "./components";
import { rows, when } from "./cloudWords";

/** The data set's Cloud tab (only with an invitation): where its copy stands, and "Send to cloud…". */
export function PushPanel({ name, blockers, go }: { name: string; blockers: string[]; go?: (to: string) => void }) {
  const [cloud, setCloud] = useState<CloudStatus | null>(null);
  const [state, setState] = useState<PushState | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    Promise.all([api.cloud(), api.pushState(name)]).then(
      ([c, s]) => {
        setCloud(c);
        setState(s);
      },
      (e) => setError((e as Error).message),
    );
  }, [name]);

  if (error) return <ErrorNote error={error} />;
  if (!cloud || !state) return <p className="muted">Loading…</p>;
  const copy = state.targets[0];
  const open = (to: string) => (e: React.MouseEvent) => {
    e.preventDefault();
    go?.(to);
  };
  return (
    <div aria-label="Cloud" className="push">
      {!copy ? (
        <p>Not in the cloud yet.</p>
      ) : copy.up_to_date ? (
        <p>
          In the cloud: the version of {when(copy.version_ms)} ({rows(copy.rows)}), as <code>{copy.cloud_name}</code> in workspace{" "}
          {copy.workspace_name ?? "not known"}.
        </p>
      ) : (
        <p>
          The cloud has an earlier version{copy.version_ms ? `: the version of ${when(copy.version_ms)}` : ""}. This data set has changed since; the
          cloud keeps the earlier version until you send again.
        </p>
      )}
      {blockers.length > 0 && (
        <p role="note" className="muted">
          This data set cannot be sent yet: {blockers.join("; ")}.
        </p>
      )}
      {cloud.signed_in ? (
        <button className="primary" disabled={blockers.length > 0 || state.sending} onClick={() => go?.(`/send?tables=${encodeURIComponent(name)}`)}>
          Send to cloud…
        </button>
      ) : (
        <p className="muted">
          <a href="/settings" onClick={open("/settings")}>
            Sign in under Settings
          </a>{" "}
          to send this data set.
        </p>
      )}
      {state.sending && <p role="status">This data set is being sent now.</p>}
    </div>
  );
}
