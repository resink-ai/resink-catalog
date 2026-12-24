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
