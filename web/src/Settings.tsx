import { useEffect, useState } from "react";
import { api } from "./api";
import { Icon, type IconName } from "./icons";
import type { Theme } from "./theme";

const CHOICES: { id: Theme; label: string; icon: IconName; hint: string }[] = [
  { id: "system", label: "Follow the system", icon: "monitor", hint: "Light or dark, as your computer is set" },
  { id: "light", label: "Light", icon: "sun", hint: "Always light" },
  { id: "dark", label: "Dark", icon: "moon", hint: "Always dark" },
];

/** What the user can set today: the theme. And which version this is, for a bug report. */
export function Settings({ theme, setTheme }: { theme: Theme; setTheme: (t: Theme) => void }) {
  const [version, setVersion] = useState<string | null>(null);
  useEffect(() => {
    api.info().then((i) => setVersion(i.version), () => setVersion(null));
  }, []);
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
      {version && (
        <section className="card" aria-labelledby="about-app">
          <h3 id="about-app">About this app</h3>
          <p className="muted">Resink Local Catalog, version {version}.</p>
        </section>
      )}
    </div>
  );
}
