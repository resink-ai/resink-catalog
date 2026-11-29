import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { App } from "./App";
import { FoldersView, SourceReview } from "./FoldersView";
import { SqlView } from "./SqlView";
import { TableDetail } from "./TablesView";

type Route = (url: string, init?: RequestInit) => unknown;
function routes(map: Record<string, Route | unknown>) {
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url.split("?")[0]}`;
    if (!(key in map)) return { ok: false, status: 404, statusText: "nf", json: async () => ({ detail: `no route ${key}` }) };
    const v = map[key];
    const body = typeof v === "function" ? (v as Route)(url, init) : v;
    return { ok: true, status: 200, statusText: "OK", json: async () => body };
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}
afterEach(() => vi.unstubAllGlobals());

const info = {
  name: "shop.orders",
  push_ready: true,
  tags: [],
  notes_total: 0,
  notes_next: null,
  notes: [],
  push_blockers: [],
  location: "x",
  schema: [
    { name: "id", type: "long", required: false },
    { name: "name", type: "string", required: false },
  ],
  snapshots: [
    { snapshot_id: 1, timestamp_ms: 1700000000000, operation: "append", added_records: 3, deleted_records: 0, total_records: 3 },
    { snapshot_id: 2, timestamp_ms: 1700000100000, operation: "append", added_records: 1, deleted_records: 0, total_records: 4 },
  ],
};

test("table detail shows schema, sample rows and snapshot history", async () => {
  routes({
    "GET /api/v1/tables/shop.orders": info,
    "GET /api/v1/tables/shop.orders/sample": { columns: ["id", "name"], rows: [[1, "ann"], [2, null]] },
  });
  render(<TableDetail name="shop.orders" />);
  expect(await screen.findByText("ready to push")).toBeInTheDocument();
  expect(screen.getByRole("columnheader", { name: "type" })).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "long" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("tab", { name: "Sample rows" }));
  expect(await screen.findByRole("cell", { name: "ann" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("tab", { name: "Snapshot history" }));
  expect(screen.getAllByRole("row")).toHaveLength(3); // header + two snapshots
});

test("a table that cannot be pushed says why", async () => {
  routes({ "GET /api/v1/tables/t": { ...info, push_ready: false, push_blockers: ["delete files"] } });
  render(<TableDetail name="t" />);
  expect(await screen.findByText(/not pushable: delete files/)).toBeInTheDocument();
});

test("SQL view runs a query with the button and with Ctrl+Enter, and shows errors", async () => {
  const f = routes({
    "GET /api/v1/tables": [{ name: "shop.orders", columns: [], snapshots: 1, rows: 4, tags: [] }],
    "POST /api/v1/query": (_u: string, init?: RequestInit) =>
      JSON.parse(String(init?.body)).sql.includes("bad")
        ? undefined
        : { columns: ["n"], rows: [[4]], truncated: false },
  });
  render(<SqlView />);
  await userEvent.click(await screen.findByRole("button", { name: "shop.orders" }));
  expect(screen.getByLabelText("SQL query")).toHaveValue('select * from "shop"."orders" limit 20');
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  expect(await screen.findByRole("cell", { name: "4" })).toBeInTheDocument();
  await userEvent.clear(screen.getByLabelText("SQL query"));
  await userEvent.type(screen.getByLabelText("SQL query"), "select 1{Control>}{Enter}{/Control}");
  await waitFor(() => expect(f.mock.calls.filter((c) => String(c[0]).includes("/query")).length).toBeGreaterThanOrEqual(2));
});

test("SQL errors are shown, not thrown", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      String(url).includes("/query")
        ? { ok: false, status: 400, statusText: "bad", json: async () => ({ detail: "only read-only SELECT statements are allowed" }) }
        : { ok: true, status: 200, statusText: "OK", json: async () => [] },
    ),
  );
  render(<SqlView />);
  await userEvent.type(screen.getByLabelText("SQL query"), "drop table x");
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/read-only/);
});

test("changing a column type saves it, refreshes the preview and imports with the change", async () => {
  const source = { id: 7, path: "/d/s.csv", format: "csv", target_table: "d.s", mode: "overwrite", status: "proposed", error: null, rows: null, column_types: {} };
  const preview = (type: string) => ({
    source,
    columns: [
      { name: "id", inferred: "long", type },
      { name: "name", inferred: "string", type: "string" },
    ],
    rows: [{ id: type === "string" ? "1" : 1, name: "ann" }],
    total_rows: 1,
    error: null,
  });
  let current = "long";
  const f = routes({
    "GET /api/v1/sources/7/preview": () => preview(current),
    "POST /api/v1/sources/7/types": (_u: string, init?: RequestInit) => {
      current = JSON.parse(String(init?.body)).column_types.id ?? "long";
      return source;
    },
    "POST /api/v1/sources/import": [{ source_id: 7, path: "/d/s.csv", table: "d.s", outcome: "created", rows: 1, error: null }],
  });
  const done = vi.fn();
  render(<SourceReview source={source} onDone={done} />);
  const select = await screen.findByLabelText("Type of id");
  expect(select).toHaveValue("long");
  await userEvent.selectOptions(select, "string");
  await waitFor(() => expect(screen.getByLabelText("Type of id")).toHaveValue("string"));
  expect(screen.getByText("inferred long")).toBeInTheDocument();
  expect(await screen.findByRole("cell", { name: "1" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Import this file" }));
  await waitFor(() => expect(done).toHaveBeenCalled());
  const importCall = f.mock.calls.find((c) => String(c[0]).endsWith("/sources/import"))!;
  expect(JSON.parse(String((importCall[1] as RequestInit).body))).toEqual({ source_id: 7, column_types: { id: "string" } });
});

test("the theme button cycles and sets the attribute on the page", async () => {
  routes({ "GET /api/v1/tables": [] });
  localStorage.clear();
  render(<App />);
  const btn = screen.getByRole("button", { name: /Theme: system/ });
  await userEvent.click(btn);
  expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  await userEvent.click(screen.getByRole("button", { name: /Theme: light/ }));
  expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  await userEvent.click(screen.getByRole("button", { name: /Theme: dark/ }));
  expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
});

test("navigation links switch between the three sections", async () => {
  routes({ "GET /api/v1/tables": [], "GET /api/v1/roots": [], "GET /api/v1/sources": [] });
  render(<App />);
  await userEvent.click(screen.getByRole("link", { name: "Folders" }));
  expect(await screen.findByRole("heading", { name: "Folders" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("link", { name: "SQL" }));
  expect(await screen.findByRole("heading", { name: "SQL" })).toBeInTheDocument();
});

test("what the AI wrote is marked ai, what the user wrote is marked you", async () => {
  routes({
    "GET /api/v1/tables/shop.orders": {
      ...info,
      tags: [
        { id: 1, tag: "sales", source: "ai" },
        { id: 2, tag: "finance", source: "user" },
      ],
      notes_total: 2,
      notes: [
        { id: 1, target: "shop.orders", body: "One row per order.", author: "ai", created_at: "2026-11-14T10:00:00+00:00" },
        { id: 2, target: "shop.orders.id", body: "Order number.", author: "user", created_at: "2026-11-14T11:00:00+00:00" },
      ],
    },
  });
  render(<TableDetail name="shop.orders" />);
  await userEvent.click(await screen.findByRole("tab", { name: /Notes and tags \(4\)/ }));
  const ai = screen.getByText("One row per order.").closest("li")!;
  expect(ai).toHaveClass("ai");
  expect(ai.querySelector('[aria-label="written by ai"]')).not.toBeNull();
  const mine = screen.getByText("Order number.").closest("li")!;
  expect(mine).toHaveClass("user");
  expect(mine.querySelector('[aria-label="written by you"]')).not.toBeNull();
  expect(mine).toHaveTextContent("id"); // the column the note is about
  const tags = screen.getByRole("list", { name: "Tags (editable)" });
  expect(tags.querySelector(".tag.ai")).toHaveTextContent("sales");
  expect(tags.querySelector(".tag.user")).toHaveTextContent("finance");
});

test("adding a note and a tag, and deleting a note, call the API and reload", async () => {
  let notes: unknown[] = [];
  const f = routes({
    "GET /api/v1/tables/shop.orders": () => ({ ...info, tags: [], notes, notes_total: notes.length }),
    "POST /api/v1/tables/shop.orders/notes": (_u: string, init?: RequestInit) => {
      notes = [{ id: 9, target: JSON.parse(String(init?.body)).target, body: JSON.parse(String(init?.body)).body, author: "user", created_at: "2026-11-14T10:00:00+00:00" }];
      return notes[0];
    },
    "POST /api/v1/tables/shop.orders/tags": [],
    "DELETE /api/v1/notes/9": () => {
      notes = [];
      return { removed: 9 };
    },
  });
  render(<TableDetail name="shop.orders" />);
  await userEvent.click(await screen.findByRole("tab", { name: /Notes and tags/ }));
  await userEvent.selectOptions(screen.getByLabelText("About"), "shop.orders.id");
  await userEvent.type(screen.getByLabelText("Note"), "Order number");
  await userEvent.click(screen.getByRole("button", { name: "Add note" }));
  expect(await screen.findByText("Order number")).toBeInTheDocument();
  const post = f.mock.calls.find((c) => String(c[0]).endsWith("/notes"))!;
  expect(JSON.parse(String((post[1] as RequestInit).body))).toEqual({ body: "Order number", target: "shop.orders.id" });
  await userEvent.type(screen.getByLabelText("Add tags (comma separated)"), "sales, finance");
  await userEvent.click(screen.getByRole("button", { name: "Add" }));
  await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).endsWith("/tags"))).toBe(true));
  await userEvent.click(screen.getByRole("button", { name: "Delete note 9" }));
  expect(await screen.findByText("No notes yet.")).toBeInTheDocument();
});

test("long note lists come a page at a time, with a button for the next page", async () => {
  const note = (id: number) => ({ id, target: "shop.orders", body: `note ${id}`, author: "ai", created_at: "2026-11-14T10:00:00+00:00" });
  const f = routes({
    "GET /api/v1/tables/shop.orders": (url: string) =>
      url.includes("notes_after=2")
        ? { ...info, notes: [note(3)], notes_total: 3, notes_next: null }
        : { ...info, notes: [note(1), note(2)], notes_total: 3, notes_next: 2 },
  });
  render(<TableDetail name="shop.orders" />);
  await userEvent.click(await screen.findByRole("tab", { name: /Notes and tags \(3\)/ }));
  expect(screen.queryByText("note 3")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Show more notes (2 of 3)" }));
  expect(await screen.findByText("note 3")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Show more notes/ })).toBeNull();
  expect(f).toBeDefined();
});

// ---------- default namespace and name clashes ----------

test("SQL view: a default namespace is sent with the query and chips drop it for that namespace", async () => {
  sessionStorage.clear();
  const f = routes({
    "GET /api/v1/tables": [
      { name: "pagila.customer", columns: [], snapshots: 1, rows: 2, tags: [] },
      { name: "chinook.customer", columns: [], snapshots: 1, rows: 1, tags: [] },
    ],
    "POST /api/v1/query": { columns: ["n"], rows: [[2]], truncated: false },
  });
  render(<SqlView />);
  await userEvent.selectOptions(await screen.findByLabelText("Default namespace"), "pagila");
  await userEvent.click(screen.getByRole("button", { name: "pagila.customer" }));
  expect(screen.getByLabelText("SQL query")).toHaveValue('select * from "customer" limit 20'); // plain name
  await userEvent.click(screen.getByRole("button", { name: "chinook.customer" }));
  expect(screen.getByLabelText("SQL query")).toHaveValue('select * from "chinook"."customer" limit 20'); // other namespace
  await userEvent.clear(screen.getByLabelText("SQL query"));
  await userEvent.type(screen.getByLabelText("SQL query"), "select count(*) from customer");
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByRole("cell", { name: "2" });
  const call = f.mock.calls.find((c) => String(c[0]).includes("/query"))!;
  expect(JSON.parse(String(call[1]?.body))).toEqual({ sql: "select count(*) from customer", namespace: "pagila" });
});

test("SQL view: with no default namespace chosen, none is sent; the choice is remembered in this tab", async () => {
  sessionStorage.clear();
  const f = routes({
    "GET /api/v1/tables": [{ name: "a.t", columns: [], snapshots: 1, rows: 1, tags: [] }],
    "POST /api/v1/query": { columns: ["n"], rows: [[1]], truncated: false },
  });
  const first = render(<SqlView />);
  await userEvent.type(await screen.findByLabelText("SQL query"), "select 1");
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByRole("cell", { name: "1" });
  expect(JSON.parse(String(f.mock.calls.find((c) => String(c[0]).includes("/query"))![1]?.body))).toEqual({ sql: "select 1" });
  await userEvent.selectOptions(screen.getByLabelText("Default namespace"), "a");
  first.unmount();
  render(<SqlView />);
  expect(await screen.findByLabelText("Default namespace")).toHaveValue("a");
});

test("a file in a name clash asks for a table name and saves the one chosen", async () => {
  const clash = (id: number, path: string): Record<string, unknown> => ({
    id, root_id: 1, path, format: "csv", target_table: "db.orders", mode: "overwrite", status: "clash",
    error: "the table name db.orders is wanted by more than one file", rows: null, column_types: {},
  });
  let sources = [clash(1, "/d/db/orders.csv"), clash(2, "/d/db/old/orders.csv")];
  const f = routes({
    "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { clash: 2 } }],
    "GET /api/v1/sources": () => sources,
    "POST /api/v1/sources/2/table": (_u: string, init?: RequestInit) => {
      sources = sources.map((s) => (s.id === 2 ? { ...s, status: "proposed", error: null, target_table: JSON.parse(String(init?.body)).table } : s));
      return sources[1];
    },
  });
  render(<FoldersView go={() => {}} />);
  expect(await screen.findByRole("note")).toHaveTextContent(/want the same table name/);
  const box = screen.getByLabelText("Table name for orders.csv", { selector: "#table-2" });
  await userEvent.clear(box);
  await userEvent.type(box, "db.orders_old");
  await userEvent.click(within(box.closest("form")!).getByRole("button", { name: "Use this name" }));
  await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).endsWith("/sources/2/table"))).toBe(true));
  const call = f.mock.calls.find((c) => String(c[0]).endsWith("/sources/2/table"))!;
  expect(JSON.parse(String(call[1]?.body))).toEqual({ table: "db.orders_old" });
  expect(await screen.findByText("db.orders_old")).toBeInTheDocument();
});

test("what was changed to make a file importable is shown in the preview and after the import", async () => {
  const source = { id: 3, path: "/d/film.parquet", format: "parquet", target_table: "d.film", mode: "overwrite", status: "proposed", error: null, rows: null, column_types: {} };
  const note = "column x: the file gives it no type (every value is null); stored as a nullable string.";
  routes({
    "GET /api/v1/sources/3/preview": { source, columns: [{ name: "x", inferred: "string", type: "string" }], rows: [{ x: null }], total_rows: 1, error: null, notes: [note] },
    "POST /api/v1/sources/import": [{ source_id: 3, path: "/d/film.parquet", table: "d.film", outcome: "created", rows: 1, error: null, notes: [note] }],
  });
  const done = vi.fn();
  render(<SourceReview source={source} onDone={done} />);
  expect(await screen.findByRole("note")).toHaveTextContent("stored as a nullable string");
  await userEvent.click(screen.getByRole("button", { name: "Import this file" }));
  await waitFor(() => expect(done).toHaveBeenCalled());
  expect(done.mock.calls[0][0][0].notes).toEqual([note]);
});

test("the folders view lists the notes of an import under the count", async () => {
  const note = "column x: the file gives it no type (every value is null); stored as a nullable string.";
  const src = { id: 1, root_id: 1, path: "/d/film.parquet", format: "parquet", target_table: "d.film", mode: "overwrite", status: "proposed", error: null, rows: null, column_types: {} };
  routes({
    "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { proposed: 1 } }],
    "GET /api/v1/sources": [src],
    "POST /api/v1/sources/import": [{ source_id: 1, path: src.path, table: "d.film", outcome: "created", rows: 1, error: null, notes: [note] }],
  });
  render(<FoldersView go={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: /Import 1 pending/ }));
  const status = await screen.findByRole("status");
  expect(status).toHaveTextContent("1 imported, 0 failed.");
  expect(status).toHaveTextContent("d.film: column x: the file gives it no type");
});

test("a SQLite table shows its database and table, and a skipped file shows why and has nothing to review", async () => {
  const base = { root_id: 1, mode: "overwrite", rows: null, column_types: {}, content_hash: null };
  const sources = [
    { ...base, id: 1, path: "/d/shop.sqlite", member: "orders", format: "sqlite", target_table: "shop.orders", status: "proposed", error: null },
    {
      ...base, id: 2, path: "/d/shop.sqlite", member: "big_orders", format: "sqlite", target_table: "shop.big_orders", status: "skipped",
      error: "a view: the catalog has tables, not views, so it is not imported. Its definition: CREATE VIEW big_orders AS select 1",
    },
    { ...base, id: 3, path: "/d/sheet.xlsx", member: "", format: "xlsx", target_table: "", status: "skipped", error: "spreadsheet: export it as CSV" },
  ];
  routes({
    "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { proposed: 1, skipped: 2 } }],
    "GET /api/v1/sources": sources,
  });
  render(<FoldersView go={() => {}} />);
  expect((await screen.findAllByText("shop.sqlite")).length).toBe(2); // the table and the view of that database
  expect(screen.getByText("› orders")).toBeInTheDocument();
  expect(screen.getByText(/a view: the catalog has tables, not views/)).toBeInTheDocument();
  expect(screen.getByText("spreadsheet: export it as CSV")).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "Review" })).toHaveLength(1); // only the table can be reviewed
  expect(screen.getByRole("button", { name: /Import 1 pending/ })).toBeInTheDocument(); // skipped files are not pending
});

// ---------- rename, drop, and files whose table was dropped ----------

const detailRoutes = (extra: Record<string, unknown> = {}) =>
  routes({
    "GET /api/v1/tables/shop.orders": info,
    "GET /api/v1/tables/shop.orders/sample": { columns: ["id"], rows: [[1]] },
    ...extra,
  });

test("renaming a table asks for the new name and goes to the table under it", async () => {
  const go = vi.fn();
  const f = detailRoutes({ "POST /api/v1/tables/shop.orders/rename": { renamed: "shop.orders", to: "crm.sales", sources: 1 } });
  render(<TableDetail name="shop.orders" go={go} />);
  await userEvent.click(await screen.findByRole("button", { name: "Rename" }));
  const box = screen.getByLabelText("New name");
  await userEvent.clear(box);
  await userEvent.type(box, "crm.sales");
  await userEvent.click(screen.getByRole("button", { name: "Rename" }));
  await waitFor(() => expect(go).toHaveBeenCalledWith("/tables/crm.sales"));
  const call = f.mock.calls.find((c) => String(c[0]).endsWith("/rename"))!;
  expect(JSON.parse(String(call[1]?.body))).toEqual({ to: "crm.sales" });
});

test("a refused rename shows the reason and stays", async () => {
  const go = vi.fn();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) =>
      init?.method === "POST"
        ? { ok: false, status: 400, statusText: "bad", json: async () => ({ detail: "a table named shop.x exists already" }) }
        : { ok: true, status: 200, statusText: "OK", json: async () => (String(url).includes("/sample") ? { columns: [], rows: [] } : info) },
    ),
  );
  render(<TableDetail name="shop.orders" go={go} />);
  await userEvent.click(await screen.findByRole("button", { name: "Rename" }));
  await userEvent.type(screen.getByLabelText("New name"), "x");
  await userEvent.click(screen.getByRole("button", { name: "Rename" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("exists already");
  expect(go).not.toHaveBeenCalled();
});

test("dropping a table asks first, says what stays, and only then deletes", async () => {
  const go = vi.fn();
  const f = detailRoutes({ "DELETE /api/v1/tables/shop.orders": { dropped: "shop.orders", sources: 1 } });
  render(<TableDetail name="shop.orders" go={go} />);
  await userEvent.click(await screen.findByRole("button", { name: "Drop table" }));
  const dialog = screen.getByRole("alertdialog", { name: "Drop shop.orders" });
  expect(dialog).toHaveTextContent("delete its data");
  expect(dialog).toHaveTextContent("marked dropped");
  expect(f.mock.calls.some((c) => c[1]?.method === "DELETE")).toBe(false); // nothing happened yet
  await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Drop table" }));
  await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Drop table" }));
  await waitFor(() => expect(go).toHaveBeenCalledWith("/tables"));
  expect(f.mock.calls.filter((c) => c[1]?.method === "DELETE")).toHaveLength(1);
});

test("a file whose table was dropped offers re-import and forget", async () => {
  const dropped = { id: 4, root_id: 1, path: "/d/orders.csv", member: "", format: "csv", target_table: "shop.orders", mode: "overwrite", status: "dropped", error: "the table was dropped; import this file again, or forget it", rows: null, column_types: {} };
  let sources: unknown[] = [dropped];
  const f = routes({
    "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { dropped: 1 } }],
    "GET /api/v1/sources": () => sources,
    "POST /api/v1/sources/import": () => {
      sources = [{ ...dropped, status: "imported", error: null }];
      return [{ source_id: 4, path: dropped.path, table: "shop.orders", outcome: "created", rows: 1, error: null }];
    },
    "DELETE /api/v1/sources/4": () => {
      sources = [{ ...dropped, status: "forgotten", error: null }];
      return sources[0];
    },
  });
  const first = render(<FoldersView go={() => {}} />);
  expect(await screen.findByText(/the table was dropped/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Re-import shop.orders" }));
  await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).endsWith("/sources/import"))).toBe(true));
  expect(JSON.parse(String(f.mock.calls.find((c) => String(c[0]).endsWith("/sources/import"))![1]?.body))).toEqual({ source_id: 4 });
  first.unmount();
  sources = [dropped];
  render(<FoldersView go={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: "Forget orders.csv" }));
  await waitFor(() => expect(f.mock.calls.some((c) => c[1]?.method === "DELETE")).toBe(true));
  expect(await screen.findByText("forgotten")).toBeInTheDocument();
});

test("forgetting one table of a database file names the table", async () => {
  const t = { id: 9, root_id: 1, path: "/d/chinook.sqlite", member: "genres", format: "sqlite", target_table: "chinook.genres", mode: "overwrite", status: "dropped", error: "the table was dropped; import this file again, or forget it", rows: null, column_types: {} };
  routes({
    "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { dropped: 1 } }],
    "GET /api/v1/sources": [t],
    "DELETE /api/v1/sources/9": { ...t, status: "forgotten" },
  });
  render(<FoldersView go={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: "Forget genres of chinook.sqlite" }));
  expect(await screen.findByText("Stopped tracking genres of chinook.sqlite.")).toBeInTheDocument();
});
