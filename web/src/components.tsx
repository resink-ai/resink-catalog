import type { ReactNode } from "react";
import { formatCell, isNumberType } from "./api";
import { Icon, type IconName } from "./icons";

const DATE_TIME = /^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/;

/** Numbers and dates are right-aligned in even-width figures, so a column of them reads down. */
export function columnKinds(columns: string[], rows: unknown[][]): ("num" | "date" | null)[] {
  return columns.map((_, j) => {
    let kind: "num" | "date" | null = null;
    for (const r of rows) {
      const v = r[j];
      if (v === null || v === undefined) continue;
      const k = typeof v === "number" ? "num" : typeof v === "string" && DATE_TIME.test(v) ? "date" : null;
      if (k === null || (kind !== null && k !== kind)) return null;
      kind = k;
    }
    return kind;
  });
}

/** A table of rows. A cell is right aligned when it is a number or a date, or when `types` says its column is a number
 * (an exact amount comes as text). */
export function DataTable({ columns, rows, caption, types }: { columns: string[]; rows: unknown[][]; caption?: string; types?: string[] }) {
  if (columns.length === 0) return <p className="muted">No columns.</p>;
  const kinds = columnKinds(columns, rows);
  return (
    <div className="table-wrap">
      <table className="data">
        {caption && <caption className="sr-only">{caption}</caption>}
        <thead>
          <tr>
            {columns.map((c, j) => (
              <th key={j} scope="col" className={kinds[j] ? "num" : undefined}>
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {r.map((v, j) => (
                <td key={j} className={kinds[j] || typeof v === "number" || isNumberType(types?.[j]) ? "num" : undefined}>
                  {kinds[j] === "date" ? String(v).replace("T", " ") : formatCell(v)}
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

/** A file's state in plain words (the API's status names stay as they are). */
const STATUS_WORDS: Record<string, string> = {
  imported: "Imported",
  proposed: "Not imported yet",
  waiting: "Waiting for you",
  error: "Couldn't read",
  clash: "Name taken twice",
  changed: "Changed",
  skipped: "Not imported",
  dropped: "Removed",
  missing: "File gone",
  forgotten: "Forgotten",
};
export const statusWords = (s: string): string => STATUS_WORDS[s] ?? s;

/** Amber and red only for what needs the user (the states counted in attention.ts); a removed data set is the user's own
 * choice, and a file skipped for a known reason is information. */
export const statusTone = (s: string): "ok" | "warn" | "bad" | "info" | "plain" =>
  s === "imported" ? "ok" : s === "error" || s === "missing" ? "bad" : s === "changed" || s === "clash" || s === "waiting" ? "warn" : s === "dropped" || s === "forgotten" || s === "skipped" ? "plain" : "info";

/** What a column holds, in words; the API's type names (`long`, `double`, ...) stay as they are. */
const TYPE_WORDS: Record<string, string> = {
  string: "text",
  long: "whole number",
  int: "whole number",
  integer: "whole number",
  double: "number",
  float: "number",
  boolean: "yes or no",
  date: "date",
  timestamp: "date and time",
  timestamptz: "date and time",
  "timestamp with time zone": "date and time",
  bigint: "whole number",
  smallint: "whole number",
  tinyint: "whole number",
  hugeint: "whole number",
  real: "number",
  varchar: "text",
  bool: "yes or no",
};
/** A decimal is an exact number (an amount), told apart from a double, which is also a number. */
const DECIMAL = /^decimal\(\s*\d+\s*,\s*(\d+)\s*\)$/i;
export const typeWords = (t: string): string => {
  const d = DECIMAL.exec(t.trim());
  if (d) return d[1] === "0" ? "exact whole number" : `exact number, ${d[1]} ${d[1] === "1" ? "decimal" : "decimals"}`;
  return TYPE_WORDS[t.toLowerCase()] ?? (t.toLowerCase().startsWith("decimal") ? "exact number" : t);
};

/**
 * A page outside this app: an ordinary link that opens a new browser tab (the desktop app opens it in the system
 * browser). Never window.open, which a desktop window may block.
 */
export function OutsideLink({ href, children, className }: { href: string; children: ReactNode; className?: string }) {
  return (
    <a href={href} target="_blank" rel="noopener" className={className}>
      {children}
    </a>
  );
}
