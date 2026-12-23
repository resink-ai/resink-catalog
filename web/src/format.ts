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
