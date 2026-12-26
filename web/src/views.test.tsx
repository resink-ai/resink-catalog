import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { App } from "./App";
import { FoldersView, SourceReview } from "./FoldersView";
import { DetailsPanel, TableDetail } from "./TablesView";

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

test("a data set's page shows rows first, then columns in words, notes and versions; no engine words outside For developers", async () => {
  routes({
    "GET /api/v1/tables/shop.orders": info,
    "GET /api/v1/tables/shop.orders/sample": { columns: ["id", "name"], rows: [[1, "ann"], [2, null]] },
  });
  const { container } = render(<TableDetail name="shop.orders" />);
  expect(await screen.findByRole("heading", { name: "orders" })).toBeInTheDocument();
  expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Rows", "Columns", "Notes (0)", "Versions", "Data profile"]); // no invitation: no Cloud tab
  expect(await screen.findByRole("cell", { name: "ann" })).toBeInTheDocument(); // Rows is the first tab
  expect(container.querySelector(".obj-facts")).toHaveTextContent("4 rows");
  await userEvent.click(screen.getByRole("tab", { name: "Columns" }));
  expect(screen.getByRole("columnheader", { name: "Holds" })).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "whole number" })).toBeInTheDocument();
  const visible = () => [...container.querySelectorAll("*")].filter((e) => !e.closest("details.dev") && e.children.length === 0).map((e) => e.textContent).join(" ");
  expect(visible()).not.toMatch(/namespace|snapshot|iceberg|mcp|schema|\btags?\b/i);
  await userEvent.click(screen.getByRole("tab", { name: "Versions" }));
  expect(screen.getAllByRole("row")).toHaveLength(3); // header + two versions
  expect(visible()).not.toMatch(/namespace|snapshot|iceberg|mcp|schema/i);
});

test("the schema says in plain words what a column the import added holds", async () => {
  const about = "the exact moment, in UTC, of the time in Created at; Created at keeps the clock as written in the file (the shop's own time, which gives its day). (added by the import)";
  routes({
    "GET /api/v1/tables/shop.orders": {
      ...info,
      schema: [
        { name: "Created at", type: "timestamp", required: false, about: null },
        { name: "Created at (UTC)", type: "timestamptz", required: false, about },
      ],
    },
  });
  render(<TableDetail name="shop.orders" />);
  await userEvent.click(await screen.findByRole("tab", { name: "Columns" }));
  expect(await screen.findByRole("columnheader", { name: "About" })).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: about })).toBeInTheDocument();
});

test("a column's unit shows where the column is listed", async () => {
  routes({
    "GET /api/v1/tables/shop.stock": {
      ...info,
      schema: [
        { name: "sku", type: "string", required: false, about: null },
        { name: "Unit cost", type: "decimal(18, 2)", required: false, about: null, unit: "$" },
      ],
    },
  });
  render(<TableDetail name="shop.stock" />);
  await userEvent.click(await screen.findByRole("tab", { name: "Columns" }));
  expect(await screen.findByRole("cell", { name: "Unit: $" })).toBeInTheDocument();
});

test("a data set that cannot be sent says why under Cloud", async () => {
  routes({
    "GET /api/v1/tables/t": { ...info, push_ready: false, push_blockers: ["delete files"] },
    "GET /api/v1/cloud": { invited: true, invitation: "https://cloud.test", signed_in: false, login: { state: "idle" } },
    "GET /api/v1/tables/shop.orders/push": { table: "shop.orders", current_snapshot_id: "5", targets: [], sending: false },
  });
  render(<TableDetail name="t" />);
  await userEvent.click(await screen.findByRole("tab", { name: "Cloud" }));
  expect(await screen.findByText("This data set cannot be sent yet: delete files.")).toBeInTheDocument();
});

test("changing a column type refreshes the preview; only the import saves it", async () => {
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
    "POST /api/v1/sources/7/preview": (_u: string, init?: RequestInit) => preview(JSON.parse(String(init?.body)).column_types.id ?? current),
    "POST /api/v1/sources/import": [{ source_id: 7, path: "/d/s.csv", table: "d.s", outcome: "created", rows: 1, error: null }],
  });
  const done = vi.fn();
  render(<SourceReview source={source} onDone={done} />);
  const select = await screen.findByLabelText("Type of id");
  expect(select).toHaveValue("long");
  await userEvent.selectOptions(select, "string");
  await waitFor(() => expect(screen.getByLabelText("Type of id")).toHaveValue("string"));
  expect(screen.getByText("guessed whole number")).toBeInTheDocument();
  expect(within(select).getByRole("option", { name: "text" })).toHaveValue("string"); // the API's type names stay
  expect(await screen.findByRole("cell", { name: "1" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Import this file" }));
  await waitFor(() => expect(done).toHaveBeenCalled());
  const importCall = f.mock.calls.find((c) => String(c[0]).endsWith("/sources/import"))!;
  expect(JSON.parse(String((importCall[1] as RequestInit).body))).toEqual({ source_id: 7, column_types: { id: "string" } });
  expect(f.mock.calls.some((c) => String(c[0]).endsWith("/types"))).toBe(false); // only the import saves them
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

test("the sidebar has Home, Data, Queries and Settings; Data holds Data sets and Folders", async () => {
  routes({ "GET /api/v1/tables": [], "GET /api/v1/explore": { namespaces: [] }, "GET /api/v1/roots": [], "GET /api/v1/sources": [], "GET /api/v1/info": { name: "resink-catalog", version: "9.9.9" } });
  history.pushState(null, "", "/");
  render(<App />);
  const main = screen.getByRole("navigation", { name: "Main" });
  expect(within(main).getAllByRole("link").map((a) => a.textContent)).toEqual(["Home", "Data", "Queries", "Connect", "Settings"]);
  expect(within(main).getByRole("link", { name: "Home" })).toHaveAttribute("aria-current", "page");
  await userEvent.click(within(main).getByRole("link", { name: "Data" }));
  expect(await screen.findByRole("heading", { name: "Data sets" })).toBeInTheDocument();
  expect(location.pathname).toBe("/data");
  expect(within(main).getByRole("link", { name: "Data" })).toHaveAttribute("aria-current", "page");
  await userEvent.click(within(screen.getByRole("navigation", { name: "Data" })).getByRole("link", { name: "Folders" }));
  expect(await screen.findByRole("heading", { name: "Folders" })).toBeInTheDocument();
  expect(location.pathname).toBe("/data/folders");
  expect(within(main).getByRole("link", { name: "Data" })).toHaveAttribute("aria-current", "page"); // Folders is part of Data
  await userEvent.click(within(main).getByRole("link", { name: "Queries" }));
  expect(await screen.findByRole("heading", { name: "Queries" })).toBeInTheDocument();
  expect(location.pathname).toBe("/queries");
  expect(screen.queryByRole("navigation", { name: "Data" })).not.toBeInTheDocument();
  await userEvent.click(within(main).getByRole("link", { name: "Settings" }));
  expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
  expect(await screen.findByText(/Resink Local Catalog 9\.9\.9/)).toBeInTheDocument();
  history.pushState(null, "", "/");
});

test("the theme can be chosen in Settings, and the choice is kept", async () => {
  routes({ "GET /api/v1/info": { name: "resink-catalog", version: "1" } });
  localStorage.clear();
  history.pushState(null, "", "/settings");
  render(<App />);
  expect(screen.getByRole("radio", { name: /Follow the system/ })).toBeChecked();
  await userEvent.click(screen.getByRole("radio", { name: /Dark/ }));
  expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  expect(screen.getByRole("button", { name: /Theme: dark/ })).toBeInTheDocument(); // the sidebar button agrees
  expect(localStorage.getItem("rc-theme")).toBe("dark");
  await userEvent.click(screen.getByRole("radio", { name: /Follow the system/ }));
  expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  history.pushState(null, "", "/");
});

const overview = (tables: number, problems: { kind: string; count: number }[] = []) => ({
  counts: { namespaces: 1, tables, rows: 10, size_bytes: 100, sources: 3 },
  recent_imports: [],
  recent_pushes: [],
  problems: problems.map((p) => ({ ...p, title: p.kind, link: "/folders", items: [] })),
});

test("the sidebar says all data is up to date when nothing needs the user", async () => {
  routes({ "GET /api/v1/overview": overview(3, [{ kind: "dropped", count: 2 }]), "GET /api/v1/questions": [], "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { imported: 3, dropped: 2 } }] });
  history.pushState(null, "", "/");
  render(<App />);
  const side = screen.getByRole("complementary");
  expect(await within(side).findByText("All data up to date")).toBeInTheDocument(); // removed data sets are not problems
  expect(within(side).queryByLabelText(/need attention/)).not.toBeInTheDocument();
});

test("the sidebar counts failed and waiting files, with an icon and words, and leads to them", async () => {
  routes({
    "GET /api/v1/overview": overview(3, [{ kind: "error", count: 1 }, { kind: "dropped", count: 4 }]),
    "GET /api/v1/questions": [{ id: 8, path: "/d/b.csv", status: "waiting" }],
    "GET /api/v1/roots": [],
    "GET /api/v1/sources": [],
  });
  history.pushState(null, "", "/");
  render(<App />);
  const side = screen.getByRole("complementary");
  const button = await within(side).findByRole("button", { name: /2 files need attention/ });
  expect(button.querySelector("svg")).not.toBeNull();
  expect(within(side).getByLabelText("2 files need attention")).toHaveTextContent("2"); // on Data in the sidebar
  await userEvent.click(button);
  expect(await screen.findByRole("heading", { name: "Folders" })).toBeInTheDocument();
  history.pushState(null, "", "/");
});

test("the sidebar says how many files are found but not imported yet", async () => {
  routes({ "GET /api/v1/overview": overview(0), "GET /api/v1/questions": [], "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { proposed: 4 } }] });
  history.pushState(null, "", "/");
  render(<App />);
  expect(await within(screen.getByRole("complementary")).findByRole("button", { name: /4 files not imported yet/ })).toBeInTheDocument();
});

test("the sidebar says nothing about health when the overview cannot be read", async () => {
  routes({});
  history.pushState(null, "", "/");
  render(<App />);
  await waitFor(() => expect(screen.getByRole("navigation", { name: "Main" })).toBeInTheDocument());
  expect(screen.queryByText("All data up to date")).not.toBeInTheDocument();
  expect(screen.queryByText(/need attention/)).not.toBeInTheDocument();
});

test("notes stay visible, marked by who wrote them; tags stay in the engine but are not shown", async () => {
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
  await userEvent.click(await screen.findByRole("tab", { name: "Notes (2)" }));
  const ai = screen.getByText("One row per order.").closest("li")!;
  expect(ai).toHaveClass("ai");
  expect(ai.querySelector('[aria-label="written by ai"]')).not.toBeNull();
  const mine = screen.getByText("Order number.").closest("li")!;
  expect(mine).toHaveClass("user");
  expect(mine.querySelector('[aria-label="written by you"]')).not.toBeNull();
  expect(ai).toHaveTextContent("Written by AI");
  expect(mine).toHaveTextContent("Written by you");
  expect(mine).toHaveTextContent("column id"); // the column the note is about
  expect(screen.queryByText("sales")).not.toBeInTheDocument();
  expect(screen.queryByText("finance")).not.toBeInTheDocument();
  expect(screen.queryByRole("list", { name: /Tags/ })).not.toBeInTheDocument();
});

test("adding and deleting a note call the API and reload; there is no way to add a tag", async () => {
  let notes: unknown[] = [];
  const f = routes({
    "GET /api/v1/tables/shop.orders": () => ({ ...info, tags: [], notes, notes_total: notes.length }),
    "POST /api/v1/tables/shop.orders/notes": (_u: string, init?: RequestInit) => {
      notes = [{ id: 9, target: JSON.parse(String(init?.body)).target, body: JSON.parse(String(init?.body)).body, author: "user", created_at: "2026-11-14T10:00:00+00:00" }];
      return notes[0];
    },
    "DELETE /api/v1/notes/9": () => {
      notes = [];
      return { removed: 9 };
    },
  });
  render(<TableDetail name="shop.orders" />);
  await userEvent.click(await screen.findByRole("tab", { name: /^Notes/ }));
  await userEvent.selectOptions(screen.getByRole("combobox", { name: "About" }), "shop.orders.id");
  await userEvent.type(screen.getByLabelText("Note"), "Order number");
  await userEvent.click(screen.getByRole("button", { name: "Add note" }));
  expect(await screen.findByText("Order number")).toBeInTheDocument();
  const post = f.mock.calls.find((c) => String(c[0]).endsWith("/notes"))!;
  expect(JSON.parse(String((post[1] as RequestInit).body))).toEqual({ body: "Order number", target: "shop.orders.id" });
  expect(screen.queryByLabelText(/tag/i)).not.toBeInTheDocument();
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
  await userEvent.click(await screen.findByRole("tab", { name: "Notes (3)" }));
  expect(screen.queryByText("note 3")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Show more notes (2 of 3)" }));
  expect(await screen.findByText("note 3")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Show more notes/ })).toBeNull();
  expect(f).toBeDefined();
});

// ---------- default namespace and name clashes ----------

test("a file in a name clash asks for a data set name and saves the one chosen", async () => {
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
  expect(await screen.findByRole("note")).toHaveTextContent(/want the same data set name/);
  const box = screen.getByLabelText("Data set name for orders.csv", { selector: "#table-2" });
  await userEvent.clear(box);
  await userEvent.type(box, "db.orders_old");
  await userEvent.click(within(box.closest("form")!).getByRole("button", { name: "Use this name" }));
  await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).endsWith("/sources/2/table"))).toBe(true));
  const call = f.mock.calls.find((c) => String(c[0]).endsWith("/sources/2/table"))!;
  expect(JSON.parse(String(call[1]?.body))).toEqual({ table: "db.orders_old" });
  expect(await screen.findByText("db.orders_old")).toBeInTheDocument();
});

test("a file waiting for an answer shows its question and choices; answering imports it", async () => {
  const question = {
    kind: "date_order", column: "Day", examples: ["08/01/2026"],
    text: "Column Day: every date can be read day first or month first, so 08/01/2026 is 8 January 2026 or 1 August 2026. Which is it?",
    choices: [
      { id: "day_first", label: "day first: 08/01/2026 is 8 January 2026" },
      { id: "month_first", label: "month first: 08/01/2026 is 1 August 2026" },
      { id: "text", label: "keep the column as text" },
    ],
    recommended: "month_first", why: "read that way, the dates span 4 days instead of 120; not proof",
  };
  let sources: Record<string, unknown>[] = [
    { id: 4, root_id: 1, path: "/d/sales_week.csv", format: "csv", target_table: "d.sales_week", mode: "overwrite", status: "waiting", error: question.text, rows: null, column_types: {}, question },
    { id: 5, root_id: 1, path: "/d/orders.csv", format: "csv", target_table: "d.orders", mode: "overwrite", status: "imported", error: null, rows: 3, column_types: {}, question: null },
  ];
  const f = routes({
    "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { waiting: 1, imported: 1 } }],
    "GET /api/v1/sources": () => sources,
    "POST /api/v1/sources/4/answer": () => {
      sources = sources.map((s) => (s.id === 4 ? { ...s, status: "imported", error: null, question: null, rows: 2 } : s));
      return [{ source_id: 4, path: "/d/sales_week.csv", table: "d.sales_week", outcome: "created", rows: 2, error: null, notes: ["column Day: read month first, as you answered"], question: null }];
    },
  });
  render(<FoldersView go={() => {}} />);
  expect(await screen.findByRole("note")).toHaveTextContent(/1 file waits for your answer/);
  const group = screen.getByRole("group", { name: "Question about sales_week.csv" });
  expect(group).toHaveTextContent("08/01/2026 is 8 January 2026 or 1 August 2026");
  expect(within(group).getAllByRole("button")).toHaveLength(3);
  expect(within(group).getByRole("button", { name: /month first.*\(recommended\)/ })).toBeInTheDocument();
  await userEvent.click(within(group).getByRole("button", { name: /^day first/ }));
  await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).endsWith("/sources/4/answer"))).toBe(true));
  const call = f.mock.calls.find((c) => String(c[0]).endsWith("/sources/4/answer"))!;
  expect(JSON.parse(String(call[1]?.body))).toEqual({ choice: "day_first" });
  expect(await screen.findByRole("status")).toHaveTextContent(/1 imported, 0 failed\./);
  expect(screen.queryByRole("group", { name: "Question about sales_week.csv" })).not.toBeInTheDocument();
});

test("a question without a recommendation says why, and an unchecked export can be checked again", async () => {
  const question = {
    kind: "repeat", column: "Name", examples: ["a.csv: Name=#4, Total=40"], records: ["#4"],
    text: "1 records of b.csv are also in other files of this export, and the copies differ. Which copy is right?",
    choices: [
      { id: "mine", label: "the copy in b.csv" },
      { id: "theirs", label: "the copy already in the table" },
      { id: "both", label: "they are different records: keep both" },
    ],
    recommended: null, why: "nothing shows which copy is right",
  };
  const sources = [
    { id: 8, root_id: 1, path: "/d/b.csv", format: "csv", target_table: "d.o", mode: "append", status: "waiting", error: question.text, rows: null, column_types: {}, question },
    { id: 9, root_id: 1, path: "/d/m_1.csv", format: "csv", target_table: "d.m", mode: "append", status: "imported", error: null, rows: 2, column_types: {}, question: null, repeats_unchecked: "you answered that no column identifies a record" },
  ];
  const f = routes({
    "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { waiting: 1, imported: 1 } }],
    "GET /api/v1/sources": () => sources,
    "POST /api/v1/sources/9/answer": () => [{ source_id: 9, path: "/d/m_1.csv", table: "d.m", outcome: "updated", rows: 2, error: null, notes: [], question: null }],
  });
  render(<FoldersView go={() => {}} />);
  const group = await screen.findByRole("group", { name: "Question about b.csv" });
  expect(within(group).queryByText(/\(recommended\)/)).not.toBeInTheDocument();
  expect(group).toHaveTextContent("No choice is recommended: nothing shows which copy is right.");
  expect(screen.getByText(/Repeats are not checked for this export/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Check repeats again" }));
  await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).endsWith("/sources/9/answer"))).toBe(true));
  const call = f.mock.calls.find((c) => String(c[0]).endsWith("/sources/9/answer"))!;
  expect(JSON.parse(String(call[1]?.body))).toEqual({ choice: "recheck" });
});

test("matched columns can be checked again, and a table that no longer receives files says so", async () => {
  const sources = [
    { id: 9, root_id: 1, path: "/d/bank_2026-11.csv", format: "csv", target_table: "d.bank", mode: "append", status: "imported", error: null, rows: 2, column_types: {}, question: null, columns_remembered: ["Counterparty is Payee"] },
  ];
  const f = routes({
    "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { imported: 1 } }],
    "GET /api/v1/sources": () => sources,
    "POST /api/v1/sources/9/answer": () => [{ source_id: 9, path: "/d/bank_2026-11.csv", table: "d.bank", outcome: "waiting", rows: null, error: null, notes: [], question: null }],
  });
  const { unmount } = render(<FoldersView go={() => {}} />);
  expect(await screen.findByText(/Columns matched for this export: Counterparty is Payee/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Check columns again" }));
  await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).endsWith("/sources/9/answer"))).toBe(true));
  const call = f.mock.calls.find((c) => String(c[0]).endsWith("/sources/9/answer"))!;
  expect(JSON.parse(String(call[1]?.body))).toEqual({ choice: "recheck_columns" });
  unmount();
  const d = {
    namespace: "d", table: "bank_2026_11", size_bytes: 10, data_files: 1, location: "file:///w", metadata_location: "m",
    format: "Iceberg v2, PARQUET", created_ms: 0, last_updated_ms: 0, last_import: null, sources: [],
    superseded: "no longer updated since 2026-12-23; its files now go to d.bank",
  };
  render(<DetailsPanel d={d} />);
  expect(screen.getByRole("status")).toHaveTextContent("This table is no longer updated since 2026-12-23; its files now go to d.bank.");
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
    "POST /api/v1/sources/replacements": [],
    "POST /api/v1/sources/import": [{ source_id: 1, path: src.path, table: "d.film", outcome: "created", rows: 1, error: null, notes: [note] }],
  });
  render(<FoldersView go={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: "Import 1 file" }));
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
  // the database is one entry: its own row, its tables under it
  const db = await screen.findByRole("rowheader", { name: /^shop\.sqlite/ });
  expect(db).toHaveTextContent("shop.sqlite database · 1 table, 1 not imported (see below)");
  expect(screen.getByRole("row", { name: /^orders shop\.orders/ })).toBeInTheDocument();
  const aside = screen.getByRole("list", { name: "Not imported from d" }); // information, under the table
  expect(screen.getByText("Not imported: 2, and why")).toBeInTheDocument();
  expect(within(aside).getByRole("list", { name: "Not imported from shop.sqlite" })).toHaveTextContent(/^Table big_orders: a view: the catalog has tables, not views/);
  expect(within(aside).getByText(/spreadsheet: export it as CSV/)).toBeInTheDocument();
  expect(screen.getAllByRole("row")).toHaveLength(3); // header, the database, its one table; skipped ones are not rows to act on
  expect(screen.getAllByRole("button", { name: "Review" })).toHaveLength(1); // only the table can be reviewed
  expect(screen.getByRole("button", { name: "Import 1 table" })).toBeInTheDocument(); // skipped ones are not pending
});

// ---------- rename, drop, and files whose table was dropped ----------

const detailRoutes = (extra: Record<string, unknown> = {}) =>
  routes({
    "GET /api/v1/tables/shop.orders": info,
    "GET /api/v1/tables/shop.orders/sample": { columns: ["id"], rows: [[1]] },
    ...extra,
  });

test("renaming a data set asks for the new name and goes to it under that name", async () => {
  const go = vi.fn();
  const f = detailRoutes({ "POST /api/v1/tables/shop.orders/rename": { renamed: "shop.orders", to: "crm.sales", sources: 1 } });
  render(<TableDetail name="shop.orders" go={go} />);
  await userEvent.click(await screen.findByRole("button", { name: "Rename" }));
  const box = screen.getByLabelText("New name");
  await userEvent.clear(box);
  await userEvent.type(box, "crm.sales");
  await userEvent.click(screen.getByRole("button", { name: "Rename" }));
  await waitFor(() => expect(go).toHaveBeenCalledWith("/data/crm.sales"));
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

test("deleting a data set asks first, says the files stay, and only then deletes", async () => {
  const go = vi.fn();
  const f = detailRoutes({ "DELETE /api/v1/tables/shop.orders": { dropped: "shop.orders", sources: 1 } });
  render(<TableDetail name="shop.orders" go={go} />);
  await userEvent.click(await screen.findByRole("button", { name: "Delete…" }));
  const dialog = screen.getByRole("alertdialog", { name: "Delete orders" });
  expect(dialog).toHaveTextContent("Delete orders from the app?");
  expect(dialog).toHaveTextContent("The files it came from stay on your computer, untouched");
  expect(f.mock.calls.some((c) => c[1]?.method === "DELETE")).toBe(false); // nothing happened yet
  await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Delete…" }));
  await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(go).toHaveBeenCalledWith("/data"));
  expect(f.mock.calls.filter((c) => c[1]?.method === "DELETE")).toHaveLength(1);
});

test("a file whose data set was deleted offers to import it again or forget it", async () => {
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
  await userEvent.click(screen.getByRole("button", { name: "Import shop.orders again" }));
  await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).endsWith("/sources/import"))).toBe(true));
  expect(JSON.parse(String(f.mock.calls.find((c) => String(c[0]).endsWith("/sources/import"))![1]?.body))).toEqual({ source_id: 4 });
  first.unmount();
  sources = [dropped];
  render(<FoldersView go={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: "Forget orders.csv" }));
  await waitFor(() => expect(f.mock.calls.some((c) => c[1]?.method === "DELETE")).toBe(true));
  expect(await screen.findByText("Forgotten")).toBeInTheDocument();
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

test("Folders marks a file that changed after it was imported, and the Home link focuses it", async () => {
  const mk = (id: number, name: string, changed: boolean) => ({ id, root_id: 1, path: `/d/${name}`, member: "", format: "csv", target_table: `d.${name.replace(".csv", "")}`, mode: "overwrite", status: "imported", error: null, rows: 2, column_types: {}, changed_since_import: changed });
  const f = routes({
    "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { imported: 2 } }],
    "GET /api/v1/sources": [mk(1, "a.csv", false), mk(2, "b.csv", true)],
    "POST /api/v1/sources/replacements": [],
    "POST /api/v1/sources/import": [{ source_id: 2, path: "/d/b.csv", table: "d.b", outcome: "updated", rows: 3, error: null }],
  });
  render(<FoldersView go={() => {}} search="?source=2" />);
  const b = await screen.findByRole("row", { name: /b\.csv/ });
  expect(within(b).getByText("Changed since import")).toBeInTheDocument();
  expect(b).toHaveAttribute("aria-current", "location"); // the file the link named
  const a = screen.getByRole("row", { name: /a\.csv/ });
  expect(within(a).queryByText("Changed since import")).not.toBeInTheDocument();
  expect(a).not.toHaveAttribute("aria-current");
  await userEvent.click(within(b).getByRole("button", { name: "Import b.csv again" }));
  await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).endsWith("/sources/import"))).toBe(true));
});

test("an exact number is told apart from a number in the words for a type", async () => {
  const { typeWords } = await import("./components");
  expect(typeWords("decimal(18,2)")).toBe("exact number, 2 decimals");
  expect(typeWords("decimal(18,1)")).toBe("exact number, 1 decimal");
  expect(typeWords("decimal(38,0)")).toBe("exact whole number");
  expect(typeWords("double")).toBe("number");
});

test("without a cloud invitation a data set's page has no Cloud tab and no cloud words", async () => {
  routes({
    "GET /api/v1/cloud": { invited: false, signed_in: false },
    "GET /api/v1/tables/shop.orders": info,
    "GET /api/v1/tables/shop.orders/sample": { columns: ["id", "name"], rows: [[1, "ann"]] },
  });
  const { container } = render(<TableDetail name="shop.orders" />);
  expect(await screen.findByRole("cell", { name: "ann" })).toBeInTheDocument();
  await waitFor(() => expect(screen.getAllByRole("tab")).toHaveLength(5));
  expect(container.textContent).not.toMatch(/cloud|push|send/i);
});
