import type { ReactNode } from "react";
import { formatCell } from "./api";
import { Icon, type IconName } from "./icons";

export function DataTable({ columns, rows, caption }: { columns: string[]; rows: unknown[][]; caption?: string }) {
  if (columns.length === 0) return <p className="muted">No columns.</p>;
  return (
    <div className="table-wrap">
      <table>
        {caption && <caption className="sr-only">{caption}</caption>}
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c} scope="col">
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {r.map((v, j) => (
                <td key={j} className={typeof v === "number" ? "num" : undefined}>
                  {formatCell(v)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length === 0 && <p className="muted pad">No rows.</p>}
    </div>
  );
}

export function ErrorNote({ error }: { error: string | null }) {
  return error ? (
    <p role="alert" className="error">
      {error}
    </p>
  ) : null;
}

const TONE_ICON: Partial<Record<string, IconName>> = { ok: "check", warn: "warn", bad: "xcircle" };

/** A state as a word with its icon: amber and red are never the only sign of a problem, green never the only sign that all is well. */
export function Badge({ tone, children }: { tone: "ok" | "warn" | "bad" | "info" | "plain"; children: ReactNode }) {
  const icon = TONE_ICON[tone];
  return (
    <span className={`badge ${tone}`}>
      {icon && <Icon name={icon} />}
      {children}
    </span>
  );
}

export const statusTone = (s: string): "ok" | "warn" | "bad" | "info" =>
  s === "imported" ? "ok" : s === "error" || s === "missing" ? "bad" : s === "changed" || s === "clash" || s === "skipped" || s === "dropped" || s === "waiting" ? "warn" : "info";
