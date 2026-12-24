import { useEffect, useState } from "react";
import { api } from "./api";
import { attention } from "./attention";
import { Icon } from "./icons";
import { plural } from "./format";

export type HealthState = { tables: number; attention: number; proposed: number };

/** How many files need the user (one count, the same as on Home), and how many are found but not imported yet. */
export async function readHealth(): Promise<HealthState> {
  const [ov, waiting, roots] = await Promise.all([api.overview(), api.questions().catch(() => []), api.roots().catch(() => [])]);
  const proposed = roots.reduce((n, r) => n + (r.counts.proposed ?? 0), 0);
  return { tables: ov.counts.tables, attention: attention(ov, waiting).count, proposed };
}

const CHANGED = "resink:data-changed";
/** Say that files or tables changed (an import, an answer), so the health line reads again. */
export const dataChanged = () => window.dispatchEvent(new Event(CHANGED));

/** Read again on every move (it can follow an import or an answer) and when the window comes back; null when unknown. */
export function useHealth(path: string): HealthState | null {
  const [state, setState] = useState<HealthState | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => readHealth().then((s) => alive && setState(s), () => alive && setState(null));
    void load();
    window.addEventListener("focus", load);
    window.addEventListener(CHANGED, load);
    return () => {
      alive = false;
      window.removeEventListener("focus", load);
      window.removeEventListener(CHANGED, load);
    };
  }, [path]);
  return state;
}

export const attentionText = (n: number) => `${plural(n, "file")} ${n === 1 ? "needs" : "need"} attention`;

/** The sidebar's calm health line: all is well, nothing yet, or how many files need attention (a button to them). */
export function Health({ state, go }: { state: HealthState | null; go: (to: string) => void }) {
  if (!state) return null;
  if (state.attention > 0) {
    return (
      <button className="health warn" onClick={() => go("/data/folders")}>
        <Icon name="warn" />
        <span>
          <strong>{attentionText(state.attention)}</strong>
          <span className="small">Open Folders to fix</span>
        </span>
      </button>
    );
  }
  if (state.proposed > 0) {
    return (
      <button className="health plain" onClick={() => go("/data/folders")}>
        <Icon name="info" />
        <span>
          <strong>{plural(state.proposed, "file")} not imported yet</strong>
          <span className="small">Open Folders to import</span>
        </span>
      </button>
    );
  }
  if (state.tables === 0) {
    return (
      <div className="health plain">
        <Icon name="info" />
        <span>No data yet</span>
      </div>
    );
  }
  return (
    <div className="health ok">
      <Icon name="check" />
      <span>All data up to date</span>
    </div>
  );
}
