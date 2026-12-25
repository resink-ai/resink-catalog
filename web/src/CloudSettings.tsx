import { useCallback, useEffect, useRef, useState } from "react";
import { api, type CloudAbout, type CloudStatus } from "./api";
import { OutsideLink } from "./components";

const POLL_MS = 700;
export const PREVIEW = "This is a preview. It can be offline at times. Do not send confidential data.";

/**
 * The cloud preview is by invitation. Without one, Settings shows only "I have an invitation", closed: the one place
 * in the app that names the cloud. With one: sign in, sign out, remove the invitation.
 */
export function CloudSettings({ onChange }: { onChange?: (c: CloudStatus | null) => void }) {
  const [cloud, setCloud] = useState<CloudStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [url, setUrl] = useState("");
  const alive = useRef(true);
  useEffect(() => () => void (alive.current = false), []);

  const show = useCallback(
    (c: CloudStatus | null) => {
      if (!alive.current) return;
      setCloud(c);
      onChange?.(c);
    },
    [onChange],
  );
  const refresh = useCallback(() => api.cloud().then(show, () => show(null)), [show]);
  useEffect(() => void refresh(), [refresh]);

  const [about, setAbout] = useState<CloudAbout | null>(null);
  const signedIn = !!cloud?.signed_in;
  useEffect(() => {
    setAbout(null);
    if (signedIn) api.cloudAbout().then((a) => alive.current && setAbout(a), () => undefined);
  }, [signedIn]);

  const waiting = cloud?.login?.state === "waiting";
  useEffect(() => {
    if (!waiting) return;
    const t = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(t);
  }, [waiting, refresh]);

  const run = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      const r = await fn();
      if (r && typeof r === "object" && "invited" in r) show(r as CloudStatus);
      else await refresh();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  if (!cloud) return null;
  if (!cloud.invited)
    return (
      <details className="card invitation">
        <summary>I have an invitation</summary>
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            void run(() => api.invite(url.trim()));
          }}
        >
          <label htmlFor="invited-address">Invited address</label>
          <input id="invited-address" type="url" inputMode="url" placeholder="https://…" value={url} onChange={(e) => setUrl(e.target.value)} />
          <button type="submit" className="primary" disabled={!url.trim()}>
            Connect
          </button>
        </form>
        {error && <p role="alert" className="error">{error}</p>}
      </details>
    );

  const login = cloud.login;
  const workspace = cloud.workspaces?.find((w) => w.id === cloud.target_workspace_id) ?? cloud.workspaces?.[0];
  return (
    <section className="card" aria-labelledby="cloud">
      <h3 id="cloud">Cloud preview</h3>
      {cloud.signed_in ? (
        <>
          <p>
            Signed in.
            {about?.organisation_name && ` Organisation: ${about.organisation_name}.`}
            {(about?.workspace_name ?? workspace?.name) && ` Workspace: ${about?.workspace_name ?? workspace?.name}.`}
          </p>
          <p className="muted">
            What you sent stays in the cloud. In the preview it cannot be deleted there one data set at a time, only with its whole workspace. Deleting a data set here does not delete it in the cloud.
          </p>
          <button onClick={() => void run(() => api.cloudLogout())}>Sign out</button>
        </>
      ) : (
        <>
          <p>
            Invitation for <code>{cloud.invitation}</code>. Sign in to send data sets to your organisation's workspace.
          </p>
          {login?.state === "waiting" ? (
            <p role="status">
              {login.url ? (
                <>
                  <OutsideLink href={login.url} className="button primary">
                    Open the sign-in page
                  </OutsideLink>{" "}
                  <span className="muted">It opens in your browser; this page waits until you have signed in there.</span>
                </>
              ) : (
                "Waiting for you to finish signing in."
              )}
            </p>
          ) : (
            <div className="row">
              <button className="primary" onClick={() => void run(() => api.cloudLogin())}>
                Sign in
              </button>
              <button onClick={() => void run(() => api.uninvite())}>Remove invitation</button>
            </div>
          )}
          {login?.state === "error" && login.error && (
            <p role="alert" className="error">
              Sign-in did not finish: {login.error.join(" ").replace(/\.$/, "")}. Try again.
            </p>
          )}
        </>
      )}
      <p className="muted">{PREVIEW}</p>
      {error && <p role="alert" className="error">{error}</p>}
    </section>
  );
}
