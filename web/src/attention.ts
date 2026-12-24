import type { Overview, Problem, Source } from "./api";

/**
 * What a person can do something about, counted once for every screen (sidebar, Data, Home, the health box): the
 * files waiting for an answer, then files that failed (also a name taken twice), files that are gone, and files that
 * changed and were not imported again. Files and sheets skipped for a known reason (not data, a view, a hidden or
 * empty sheet) are information, listed in Folders with the reason, and never counted. Removed data sets are the
 * user's own choice and are not counted either.
 */
export const COUNTED = ["error", "clash", "missing", "changed"] as const;

export type Attention = { waiting: Source[]; problems: Problem[]; count: number };

export function attention(ov: Pick<Overview, "problems">, waiting: Source[]): Attention {
  const problems = ov.problems.filter((p) => (COUNTED as readonly string[]).includes(p.kind));
  return { waiting, problems, count: waiting.length + problems.reduce((n, p) => n + p.count, 0) };
}

const SPREADSHEET = /\.(xls|xlsb|xlsx|xlsm|ods|numbers)$/i;
const OLD_SPREADSHEET = /\.(xls|xlsb|ods|numbers)$/i; // the formats the app does not read: saved as .xlsx, they are

/**
 * Spreadsheets the app could not read at all (an old .xls, an .ods or a .numbers file, or a workbook it could not
 * open): they likely hold data, and the person can act, so they are named in one calm line on Home and after adding
 * a folder. They are not counted as needing attention. Sheets left aside inside a workbook it did read (hidden,
 * empty, a chart) and files that are not data stay in Folders only.
 */
export function unreadSpreadsheets<T extends { status: string; path: string; member?: string | null }>(sources: T[]): T[] {
  return sources.filter((s) => s.status === "skipped" && !s.member && SPREADSHEET.test(s.path));
}

/** "2 spreadsheets are not imported: save them as .xlsx." (the fix only when it is that for every one), or null. */
export function spreadsheetText(unread: { path: string }[]): string | null {
  const n = unread.length;
  if (n === 0) return null;
  const fix = unread.every((s) => OLD_SPREADSHEET.test(s.path)) ? `: save ${n === 1 ? "it" : "them"} as .xlsx` : "";
  return `${n.toLocaleString()} ${n === 1 ? "spreadsheet is" : "spreadsheets are"} not imported${fix}.`;
}
