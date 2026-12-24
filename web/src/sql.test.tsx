import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SqlView } from "./SqlView";
import { ident, qualified } from "./sqlStore";
import { bigExplore, routes } from "./test-utils";

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

const explore = {
  namespaces: [
    { name: "pagila", tables: [{ name: "pagila.customer", table: "customer", rows: 2, columns: [{ name: "id", type: "long" }, { name: "First Name", type: "string" }], tags: [], notes: [] }] },
    { name: "chinook", tables: [{ name: "chinook.customer", table: "customer", rows: 1, columns: [{ name: "id", type: "long" }], tags: [], notes: [] }] },
  ],
};
const ok = { columns: ["n"], rows: [[2]], truncated: false };
const queryCalls = (f: ReturnType<typeof routes>) => f.mock.calls.filter((c) => String(c[0]).endsWith("/api/v1/query")).map((c) => JSON.parse(String((c[1] as RequestInit).body)));
const box = () => screen.getByLabelText("SQL query") as HTMLTextAreaElement;

test("names are quoted only when they need it", () => {
  expect(ident("customer")).toBe("customer");
  expect(ident("First Name")).toBe('"First Name"');
  expect(ident("Order")).toBe('"Order"');
  expect(ident("select")).toBe('"select"');
  expect(ident("2024")).toBe('"2024"');
  expect(ident('a"b')).toBe('"a""b"');
  expect(qualified("sqlite_sakila.film_actor")).toBe("sqlite_sakila.film_actor");
  expect(qualified("shop.Sales 2024")).toBe('shop."Sales 2024"');
});

test("the schema browser inserts names at the cursor, quoted when needed, and drops the default namespace", async () => {
  routes({ "GET /api/v1/explore": explore });
  render(<SqlView />);
  await userEvent.selectOptions(await screen.findByLabelText("Folder for names alone"), "pagila");
  const browser = screen.getByLabelText("Data sets and columns");
  await userEvent.click(within(browser).getByRole("button", { name: "pagila, 1 data set" }));
  await userEvent.click(within(browser).getByRole("button", { name: "chinook, 1 data set" }));
  await userEvent.click(within(browser).getByRole("button", { name: "Insert pagila.customer" }));
  expect(box()).toHaveValue("customer"); // a name in the default namespace is written plain
  await userEvent.click(within(browser).getByRole("button", { name: "Insert chinook.customer" }));
  expect(box().value).toContain("chinook.customer");
  await userEvent.click(within(browser).getByRole("button", { name: "Show columns of pagila.customer" }));
  await userEvent.click(within(browser).getByRole("button", { name: "Insert pagila.customer.First Name" }));
  expect(box().value).toContain('"First Name"');
});

test("the schema is handed to the editor for autocomplete, with the default namespace", async () => {
  routes({ "GET /api/v1/explore": explore });
  render(<SqlView />);
  await userEvent.selectOptions(await screen.findByLabelText("Folder for names alone"), "pagila");
  expect(JSON.parse(box().dataset.schema!)).toEqual({ "pagila.customer": ["id", "First Name"], "chinook.customer": ["id"] });
  expect(box().dataset.defaultSchema).toBe("pagila");
});

test("Run sends the whole query, or only the selected text, with the default namespace and a query id", async () => {
  const f = routes({ "GET /api/v1/explore": explore, "POST /api/v1/query": ok });
  render(<SqlView />);
  await userEvent.selectOptions(await screen.findByLabelText("Folder for names alone"), "pagila");
  await userEvent.type(box(), "select 1; select 2");
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByRole("cell", { name: "2" });
  expect(queryCalls(f)[0]).toMatchObject({ sql: "select 1; select 2", namespace: "pagila" });
  expect(queryCalls(f)[0].query_id).toMatch(/\w+/);
  box().setSelectionRange(10, 18); // "select 2"
  await userEvent.type(box(), "{Control>}{Enter}{/Control}", { initialSelectionStart: 10, initialSelectionEnd: 18 });
  await waitFor(() => expect(queryCalls(f).length).toBe(2));
  expect(queryCalls(f)[1].sql).toBe("select 2");
});

test("errors are shown, and a run shows its time", async () => {
  routes({ "GET /api/v1/explore": explore, "POST /api/v1/query": ok });
  const { unmount } = render(<SqlView />);
  await userEvent.type(await screen.findByLabelText("SQL query"), "select 1");
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  expect(await screen.findByText(/1 row · \d+ ms|1 row · [\d.]+ s/)).toBeInTheDocument();
  unmount();
  vi.stubGlobal("fetch", vi.fn(async (url: string) =>
    String(url).includes("/explore")
      ? { ok: true, status: 200, statusText: "OK", json: async () => explore }
      : { ok: false, status: 400, statusText: "bad", json: async () => ({ detail: "only read-only SELECT statements are allowed" }) }));
  render(<SqlView />);
  await userEvent.click(await screen.findByRole("button", { name: "Run" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/read-only/);
});

test("Cancel stops the wait and tells the server", async () => {
  let release: () => void = () => {};
  const f = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.endsWith("/explore")) return { ok: true, status: 200, statusText: "OK", json: async () => explore };
    if (u.endsWith("/cancel")) return { ok: true, status: 200, statusText: "OK", json: async () => ({ cancelled: true }) };
    return new Promise((_, reject) => {
      init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      release = () => reject(new Error("never"));
    });
  });
  vi.stubGlobal("fetch", f);
  render(<SqlView />);
  await userEvent.type(await screen.findByLabelText("SQL query"), "select slow");
  expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Query cancelled.");
  const id = JSON.parse(String((f.mock.calls.find((c) => String(c[0]).endsWith("/api/v1/query"))![1] as RequestInit).body)).query_id;
  expect(f.mock.calls.some((c) => String(c[0]) === `/api/v1/query/${id}/cancel`)).toBe(true);
  expect(screen.getByRole("button", { name: "Run" })).toBeEnabled();
  release();
});

test("several tabs keep their own text and namespace, and survive a reload", async () => {
  routes({ "GET /api/v1/explore": explore, "POST /api/v1/query": ok });
  const first = render(<SqlView />);
  await userEvent.type(await screen.findByLabelText("SQL query"), "select 'a'");
  await userEvent.click(screen.getByRole("button", { name: "New query tab" }));
  expect(box()).toHaveValue("");
  await userEvent.type(box(), "select 'b'");
  await userEvent.selectOptions(screen.getByLabelText("Folder for names alone"), "chinook");
  await userEvent.click(screen.getByRole("tab", { name: "Query 1" }));
  expect(box()).toHaveValue("select 'a'");
  expect(screen.getByLabelText("Folder for names alone")).toHaveValue("");
  first.unmount();
  render(<SqlView />); // a reload: tabs come back from this browser's storage
  expect(await screen.findAllByRole("tab")).toHaveLength(2);
  await userEvent.click(screen.getByRole("tab", { name: "Query 2" }));
  expect(box()).toHaveValue("select 'b'");
  await userEvent.click(screen.getByRole("button", { name: "Close Query 2" }));
  expect(screen.getAllByRole("tab")).toHaveLength(1);
});

test("history keeps what ran, in this browser only, and reopens it", async () => {
  const f = routes({ "GET /api/v1/explore": explore, "POST /api/v1/query": ok });
  render(<SqlView />);
  await userEvent.type(await screen.findByLabelText("SQL query"), "select 1");
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByRole("cell", { name: "2" });
  await userEvent.clear(box());
  await userEvent.click(screen.getByRole("button", { name: /History \(1\)/ }));
  const hist = screen.getByLabelText("Query history");
  expect(within(hist).getByText(/ms · 1 row/)).toBeInTheDocument();
  await userEvent.click(within(hist).getByRole("button", { name: /Open: select 1/ }));
  expect(box()).toHaveValue("select 1");
  expect(f.mock.calls.every((c) => !String(c[0]).includes("history"))).toBe(true); // no server involved
  await userEvent.click(screen.getByRole("button", { name: /History/ }));
  await userEvent.click(screen.getByRole("button", { name: "Clear" }));
  expect(screen.getByText("Nothing run yet.")).toBeInTheDocument();
});

test("Download CSV asks for the whole result, not the page", async () => {
  const f = routes({ "GET /api/v1/explore": explore, "POST /api/v1/query/csv": "a,b\n1,2\n" });
  const created = vi.fn(() => "blob:x");
  Object.assign(URL, { createObjectURL: created, revokeObjectURL: vi.fn() });
  render(<SqlView />);
  await userEvent.type(await screen.findByLabelText("SQL query"), "select * from t");
  await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
  await waitFor(() => expect(created).toHaveBeenCalled());
  const call = f.mock.calls.find((c) => String(c[0]).endsWith("/query/csv"))!;
  expect(JSON.parse(String((call[1] as RequestInit).body))).toEqual({ sql: "select * from t" });
});

test("the schema browser stays usable with 412 tables in 30 namespaces", async () => {
  routes({ "GET /api/v1/explore": bigExplore(30, 14) });
  render(<SqlView />);
  expect(await screen.findAllByRole("treeitem", { expanded: false })).toHaveLength(30);
});

test("column completion: the columns of the tables after FROM or JOIN, resolved in the default namespace", async () => {
  const { columnSource } = await import("./completion");
  const schema = { "chinook.tracks": ["TrackId", "Milliseconds"], "chinook.genres": ["GenreId"], "other.tracks": ["X"] };
  const ask = (doc: string, ns?: string) => {
    const pos = doc.indexOf("|");
    const text = doc.replace("|", "");
    const ctx = { state: { doc: { toString: () => text } }, matchBefore: (re: RegExp) => { const m = new RegExp(re.source + "$").exec(text.slice(0, pos)); return m ? { from: pos - m[0].length, to: pos, text: m[0] } : null; }, explicit: true };
    return columnSource(schema, ns)(ctx as never);
  };
  expect(ask("select Mil| from tracks", "chinook")?.options.map((o) => o.label)).toEqual(["TrackId", "Milliseconds"]);
  expect(ask("select | from chinook.genres")?.options.map((o) => o.label)).toEqual(["GenreId"]);
  expect(ask("select Mil| from tracks")).toBeNull(); // `tracks` is in two namespaces: no guess
  expect(ask("select a| from nope", "chinook")).toBeNull();
  expect(ask("select a| from chinook.genres g join chinook.tracks t on 1=1")?.options).toHaveLength(3);
});

test("completion: a name offered by two sources is offered once, and no keywords follow a dot", async () => {
  const { mergeCompletions } = await import("./completion");
  const ctx = (doc: string) => ({ state: { sliceDoc: (a: number, b: number) => doc.slice(a, b) } }) as never;
  const a = () => ({ from: 9, options: [{ label: "TrackId", type: "property" }, { label: "Milliseconds", type: "property" }, { label: "limit", type: "keyword" }] });
  const b = () => ({ from: 9, options: [{ label: "TrackId", type: "property" }, { label: "Milliseconds", type: "property" }, { label: "minute", type: "keyword" }] });
  const after = await mergeCompletions([a, b, "not a source"], ctx("select t.Mi from tracks t"));
  expect(after?.options.map((o) => o.label)).toEqual(["TrackId", "Milliseconds"]); // once each, no `limit`, no `minute`
  const bare = await mergeCompletions([a, b], ctx("select  Mi from tracks"));
  expect(bare?.options.map((o) => o.label)).toEqual(["TrackId", "Milliseconds", "limit", "minute"]); // keywords stay without a dot
  expect(await mergeCompletions([() => null], ctx("x"))).toBeNull();
});

test("opening /sql?table= again goes to the tab it made, and the link leaves the address bar", async () => {
  routes({ "GET /api/v1/explore": bigExplore(1, 1), "GET /api/v1/queries": [] });
  history.pushState(null, "", "/sql?table=db0.t0");
  const first = render(<SqlView search="?table=db0.t0" />);
  expect(await screen.findAllByRole("tab")).toHaveLength(2); // the empty first tab and the table's
  expect(location.search).toBe(""); // a reload now opens /sql, not the link again
  first.unmount();
  history.pushState(null, "", "/sql?table=db0.t0");
  render(<SqlView search="?table=db0.t0" />); // the same link once more (reload, or a second click)
  expect(await screen.findAllByRole("tab")).toHaveLength(2); // no third tab
  expect(screen.getByRole("tab", { name: "db0.t0", selected: true })).toBeInTheDocument();
  history.pushState(null, "", "/");
});
