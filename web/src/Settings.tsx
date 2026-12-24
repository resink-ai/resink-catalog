import { useEffect, useState } from "react";
import { api, type CloudStatus } from "./api";
import { Backup } from "./Backup";
import { Icon, type IconName } from "./icons";
import type { Theme } from "./theme";

const CHOICES: { id: Theme; label: string; icon: IconName; hint: string }[] = [
  { id: "system", label: "Follow the system", icon: "monitor", hint: "Light or dark, as your computer is set" },
  { id: "light", label: "Light", icon: "sun", hint: "Always light" },
  { id: "dark", label: "Dark", icon: "moon", hint: "Always dark" },
];

/**
 * Only what a person can use: the theme, backups, and the cloud sign-in once there is one. The technical facts
 * (version, where the data is kept, this computer's cloud id) are under Advanced, closed by default.
 */
export function Settings({ theme, setTheme }: { theme: Theme; setTheme: (t: Theme) => void }) {
  const [version, setVersion] = useState<string | null>(null);
  const [home, setHome] = useState<string | null>(null);
  const [cloud, setCloud] = useState<CloudStatus | null>(null);
  const [cloudError, setCloudError] = useState<string | null>(null);
  useEffect(() => {
    api.info().then((i) => setVersion(i.version), () => setVersion(null));
    api.backupState().then((b) => setHome(b.home), () => setHome(null));
    api.cloud().then(setCloud, () => setCloud(null));
  }, []);
  const signOut = () =>
    api.cloudLogout().then(
      () => api.cloud().then(setCloud, () => setCloud(null)),
      (e) => setCloudError((e as Error).message),
    );
  return (
    <div className="settings">
      <h2>Settings</h2>
      <section className="card" aria-labelledby="appearance">
        <h3 id="appearance">Appearance</h3>
        <fieldset className="choices">
          <legend>Theme</legend>
          {CHOICES.map((c) => (
            <label key={c.id} className="choice">
              <input type="radio" name="theme" value={c.id} checked={theme === c.id} onChange={() => setTheme(c.id)} />
              <Icon name={c.icon} />
              <span>
                <strong>{c.label}</strong>
                <span className="muted small">{c.hint}</span>
              </span>
            </label>
          ))}
        </fieldset>
      </section>
      <Backup />
      {cloud?.signed_in && (
        <section className="card" aria-labelledby="cloud">
          <h3 id="cloud">Cloud</h3>
          <p>
            Signed in to Resink Cloud{cloud.workspaces?.length ? `, workspace ${(cloud.workspaces.find((w) => w.id === cloud.target_workspace_id) ?? cloud.workspaces[0]).name}` : ""}.
          </p>
          <button onClick={() => void signOut()}>Sign out</button>
          {cloudError && <p role="alert" className="error">{cloudError}</p>}
        </section>
      )}
      <details className="card advanced">
        <summary>Advanced</summary>
        <dl>
          <dt>Version</dt>
          <dd>{version ? `Resink Local Catalog ${version}` : "unknown"}</dd>
          {home && (
            <>
              <dt>Data folder</dt>
              <dd>
                <code>{home}</code>
              </dd>
            </>
          )}
          <dt>Address of this app</dt>
          <dd>
            <code>{window.location.origin}</code>
          </dd>
          {cloud?.device_id && (
            <>
              <dt>Cloud device id</dt>
              <dd>
                <code>{cloud.device_id}</code>
              </dd>
            </>
          )}
        </dl>
      </details>
    </div>
  );
}
