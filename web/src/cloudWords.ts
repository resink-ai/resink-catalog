/** Sizes, dates and rows as the engine's cloud sentences say them (cloud/words.py): decimal sizes, 1 GB = 10^9. */

const UNITS: [number, string][] = [
  [1e12, "TB"],
  [1e9, "GB"],
  [1e6, "MB"],
  [1e3, "KB"],
];

export function size(n: number | null | undefined): string {
  if (n === null || n === undefined) return "not known";
  for (const [unit, name] of UNITS) if (n >= unit) return `${number(n / unit)} ${name}`;
  return n === 1 ? "1 byte" : `${n} bytes`;
}

const number = (v: number) => (v < 10 ? v.toFixed(1) : v.toFixed(0)).replace(/\.0$/, "");

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** 24 Dec 2026, 10:04, in local time. */
export function when(at: number | string | null | undefined): string {
  if (at === null || at === undefined) return "not known";
  const d = new Date(at);
  const two = (n: number) => String(n).padStart(2, "0");
  return `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}, ${two(d.getHours())}:${two(d.getMinutes())}`;
}

export const rows = (n: number | null | undefined): string => (n === null || n === undefined ? "not known" : n === 1 ? "1 row" : `${n.toLocaleString("en-GB")} rows`);
