import type { ImportResult } from "./api";

export function bytes(n: number): string {
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(v < 10 ? 1 : 0)} ${units[i]}`;
}

/** "1 table", "2 tables": the number and the right form of the noun (`many` when it is not just an added s). */
export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString()} ${n === 1 ? one : many}`;
}

/** The file's own name from a source path, which is a Windows path (`C:\exports\a.csv`) on Windows. */
export function fileName(path: string): string {
  return path.split(/[\\/]/).pop() ?? path;
}

const isBook = (path: string) => /\.xls[xm]$/i.test(path);

/** The file and, for a workbook or a database, the sheet or table: `orders.xlsx (Refunds)`. */
export const resultName = (r: ImportResult) => fileName(r.path) + (r.member ? ` (${r.member})` : "");

/**
 * One line per workbook or database that gave several results: `orders.xlsx: 2 sheets imported, 1 sheet waits for
 * your answer, 1 sheet left aside`. A file that gave one result needs no line.
 */
export function bookLines(results: ImportResult[]): string[] {
  const by = new Map<string, ImportResult[]>();
  for (const r of results) if (r.member) by.set(r.path, [...(by.get(r.path) ?? []), r]);
  return [...by].filter(([, rs]) => rs.length > 1).map(([path, rs]) => {
    const what = isBook(path) ? "sheet" : "table";
    const count = (o: string) => rs.filter((r) => r.outcome === o).length;
    const [waiting, failed, skipped] = [count("waiting"), count("error"), count("skipped")];
    const done = rs.length - waiting - failed - skipped;
    const parts = [
      done > 0 && `${plural(done, what)} imported`,
      waiting > 0 && `${plural(waiting, what)} ${waiting === 1 ? "waits" : "wait"} for your answer`,
      failed > 0 && `${plural(failed, what)} could not be imported`,
      skipped > 0 && `${plural(skipped, what)} left aside`,
    ].filter(Boolean);
    return `${fileName(path)}: ${parts.join(", ")}`;
  });
}
