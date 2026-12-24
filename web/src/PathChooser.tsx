import { useRef, useState } from "react";
import { desktop } from "./desktop";

/**
 * How a person names the files to bring in. In the desktop app: the system's own window ("Choose a folder",
 * "Choose a file"), with typing a path still reachable. In a plain browser, which cannot give a path, a text field.
 * The main button is never disabled up front: with nothing typed it says what is missing.
 */
export function PathChooser({
  onPath,
  busy,
  label,
  placeholder,
  submit,
  primary,
}: {
  onPath: (path: string, kind?: "folder" | "file") => void;
  busy: boolean;
  label: string; // the text field's label
  placeholder?: string;
  submit: string; // the text field's button
  primary?: boolean;
}) {
  const shell = desktop();
  const [typing, setTyping] = useState(!shell);
  const [path, setPath] = useState("");
  const [hint, setHint] = useState<string | null>(null);
  const field = useRef<HTMLInputElement>(null);
  const pick = async (kind: "folder" | "file") => {
    setHint(null);
    const p = await shell!.pickPath(kind).catch(() => null);
    if (p) onPath(p, kind);
  };
  return (
    <div className="chooser">
      {shell && (
        <div className="row">
          <button type="button" className="primary" onClick={() => void pick("folder")} aria-busy={busy || undefined}>
            Choose a folder
          </button>
          <button type="button" onClick={() => void pick("file")} aria-busy={busy || undefined}>
            Choose a file
          </button>
          <span className="muted small">or drop them on this window</span>
        </div>
      )}
      {shell && !typing && (
        <button type="button" className="link" onClick={() => { setTyping(true); setTimeout(() => field.current?.focus()); }}>
          Type a path instead
        </button>
      )}
      {typing && (
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            if (busy) return;
            if (!path.trim()) {
              setHint("Type the place of a folder or a file first.");
              field.current?.focus();
              return;
            }
            setHint(null);
            onPath(path.trim());
            setPath("");
          }}
        >
          <label htmlFor="place-path">{label}</label>
          <input
            id="place-path"
            ref={field}
            value={path}
            onChange={(e) => { setPath(e.target.value); setHint(null); }}
            placeholder={placeholder}
            autoComplete="off"
            aria-describedby={hint ? "place-hint" : undefined}
          />
          <button type="submit" className={primary && !shell ? "primary" : undefined} aria-busy={busy || undefined}>
            {busy ? "Looking…" : submit}
          </button>
        </form>
      )}
      {hint && <p id="place-hint" className="small warn-text">{hint}</p>}
    </div>
  );
}
