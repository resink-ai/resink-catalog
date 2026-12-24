import type { Overview, Problem, Source } from "./api";

/**
 * What needs the user, counted once for every screen (sidebar, Data, Home): the files waiting for an answer, then the
 * overview's problems of these kinds. Removed data sets ("dropped") are the user's own choice and are not counted.
 */
export const COUNTED = ["skipped", "error", "clash", "missing", "changed"] as const;

export type Attention = { waiting: Source[]; problems: Problem[]; count: number };

export function attention(ov: Pick<Overview, "problems">, waiting: Source[]): Attention {
  const problems = ov.problems.filter((p) => (COUNTED as readonly string[]).includes(p.kind));
  return { waiting, problems, count: waiting.length + problems.reduce((n, p) => n + p.count, 0) };
}
