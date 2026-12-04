import { vi } from "vitest";

type Route = (url: string, init?: RequestInit) => unknown;
/** Stub fetch: keys are "METHOD /path"; a value is the JSON body or a function giving it. Unknown routes are 404. */
export function routes(map: Record<string, Route | unknown>) {
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url.split("?")[0]}`;
    if (!(key in map)) return { ok: false, status: 404, statusText: "nf", json: async () => ({ detail: `no route ${key}` }) };
    const v = map[key];
    const body = typeof v === "function" ? (v as Route)(url, init) : v;
    return { ok: true, status: 200, statusText: "OK", headers: new Headers({ "X-Row-Count": "1" }), json: async () => body, text: async () => String(body), blob: async () => new Blob([String(body)]) };
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

/** A catalog like the Spider2 one, in miniature: `n` namespaces of `per` tables with a few columns each. */
export function bigExplore(n: number, per: number) {
  return {
    namespaces: Array.from({ length: n }, (_, i) => ({
      name: `db${i}`,
      tables: Array.from({ length: per }, (_, j) => ({
        name: `db${i}.t${j}`,
        table: `t${j}`,
        rows: j * 10,
        columns: [
          { name: "id", type: "long" },
          { name: j === 3 ? "customer_email" : `col${j}`, type: "string" },
        ],
        tags: j === 5 ? ["finance"] : [],
        notes: j === 7 ? ["quarterly revenue in euros"] : [],
      })),
    })),
  };
}
