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

/** An Excel workbook (the engine reads .xlsx and .xlsm); its members are sheets, a SQLite file's are tables. */
export const isWorkbook = (path: string): boolean => /\.xlsx$|\.xlsm$/i.test(path);

/** A member as a person reads it: a sheet's name, or `Sheet › Table` for an Excel Table on a sheet with several. */
export const memberWords = (member: string): string => member.replace("/", " › ");

/** Which part of its file a source is: `sheet "Oct 2026"`, `sheet "Sales", table "Q3"` (an Excel Table on a sheet),
 * `table "orders"` (in a SQLite file), or "" for a whole file. */
export function partName(path: string, member?: string | null): string {
  if (!member) return "";
  if (!isWorkbook(path)) return `table "${member}"`;
  const cut = member.indexOf("/"); // Excel allows no "/" in a sheet's name: what follows it is a table on the sheet
  return cut < 0 ? `sheet "${member}"` : `sheet "${member.slice(0, cut)}", table "${member.slice(cut + 1)}"`;
}

/** What a source is called: `orders.xlsx, sheet "Oct 2026"`, `shop.db, table "orders"`, or the file's name. */
export const sourceName = (path: string, member?: string | null): string => [fileName(path), partName(path, member)].filter(Boolean).join(", ");

/** How many files, sheets and tables some sources are: "2 files", "1 file and 3 sheets", "4 sheets". */
export function partsWords(sources: { path: string; member?: string | null }[]): string {
  let files = 0, sheets = 0, tables = 0;
  for (const s of sources) {
    if (!s.member) files++;
    else if (isWorkbook(s.path)) sheets++;
    else tables++;
  }
  const parts = [files || (!sheets && !tables) ? plural(files, "file") : "", sheets ? plural(sheets, "sheet") : "", tables ? plural(tables, "table") : ""].filter(Boolean);
  return parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}` : parts[0];
}

/**
 * One line per workbook or database that gave several results: `orders.xlsx: 2 sheets imported, 1 sheet waits for
 * your answer, 1 sheet left aside`. A file that gave one result needs no line.
 */
export function bookLines(results: ImportResult[]): string[] {
  const by = new Map<string, ImportResult[]>();
  for (const r of results) if (r.member) by.set(r.path, [...(by.get(r.path) ?? []), r]);
  return [...by].filter(([, rs]) => rs.length > 1).map(([path, rs]) => {
    const what = isWorkbook(path) ? "sheet" : "table";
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
