import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Chart, points, ticks } from "./Chart";
import { DataTable } from "./components";
import { Home } from "./Home";
import { ProfilePanel } from "./ProfilePanel";
import { SqlView } from "./SqlView";
import { bigExplore, routes } from "./test-utils";
import { Versions } from "./Versions";

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

const overview = {
  counts: { namespaces: 30, tables: 412, rows: 17719548, size_bytes: 1288490188, sources: 440 },
  recent_imports: [{ table: "chinook.tracks", path: "/d/chinook.sqlite", member: "tracks", rows: 3503, at: "2026-12-03T10:00:00+00:00" }],
  recent_pushes: [{ table: "chinook.tracks", workspace_id: "ws", target: "chinook.tracks", snapshot_id: 5, at: "2026-12-03T11:00:00+00:00" }],
  problems: [
    { kind: "clash", title: "Files that want the same table name", count: 2, link: "/folders", items: [{ id: 1, path: "/d/a/genres.csv", member: "", table: "x.genres", why: "wanted by more than one file" }] },
    { kind: "error", title: "Files that failed to import", count: 12, link: "/folders", items: [{ id: 2, path: "/d/bad.csv", member: "", table: "x.bad", why: "the file is empty" }] },
  ],
};

test("Home shows the counts, recent work, and problems that link to where they are fixed", async () => {
  routes({ "GET /api/v1/overview": overview });
  const go = vi.fn();
  render(<Home go={go} />);
  const counts = await screen.findByLabelText("Counts");
  expect(within(counts).getByText("30")).toBeInTheDocument();
  expect(within(counts).getByText("412")).toBeInTheDocument();
  expect(within(counts).getByText("17,719,548")).toBeInTheDocument();
  expect(within(counts).getByText("1.2 GB")).toBeInTheDocument();
  const problems = screen.getByLabelText("Problems to act on");
  expect(within(problems).getByText("Files that want the same table name")).toBeInTheDocument();
  expect(within(problems).getByText(/the file is empty/)).toBeInTheDocument();
  expect(within(problems).getByText("and 11 more")).toBeInTheDocument();
  await userEvent.click(within(problems).getAllByRole("link", { name: "Fix in Folders" })[0]);
  expect(go).toHaveBeenCalledWith("/folders");
  await userEvent.click(within(screen.getByLabelText("Recent imports")).getByRole("link", { name: "chinook.tracks" }));
  expect(go).toHaveBeenCalledWith("/data/chinook.tracks");
  expect(within(screen.getByLabelText("Recent pushes")).getAllByRole("cell", { name: "chinook.tracks" })).toHaveLength(2); // the data set and its cloud name
});

test("Home with nothing to fix says so in one calm line, and shows no pushes to somebody who does not use the cloud", async () => {
  routes({ "GET /api/v1/overview": { ...overview, counts: { namespaces: 1, tables: 1, rows: 0, size_bytes: 0, sources: 0 }, problems: [], recent_imports: [], recent_pushes: [] } });
  render(<Home go={vi.fn()} />);
  expect(await screen.findByText("Everything is fine")).toBeInTheDocument();
  expect(screen.queryByLabelText("Problems to act on")).not.toBeInTheDocument();
  expect(screen.getByText("No imports yet.")).toBeInTheDocument();
  expect(screen.queryByLabelText("Recent pushes")).not.toBeInTheDocument();
});

test("Home shows what the last import of each data set noted, and Recent pushes once the person is signed in to the cloud", async () => {
  localStorage.setItem("rc-import-notes", JSON.stringify({ "chinook.tracks": { at: "2026-12-03T10:00:00+00:00", notes: ["3 repeated rows left out"] } }));
  routes({
    "GET /api/v1/overview": { ...overview, problems: [], recent_pushes: [], recent_imports: [...overview.recent_imports, { ...overview.recent_imports[0], at: "2026-12-01T10:00:00+00:00" }] },
    "GET /api/v1/cloud": { signed_in: true, login: { state: "idle" } },
  });
  render(<Home go={vi.fn()} />);
  expect(await screen.findByRole("status")).toHaveTextContent(/Everything is fine.*Last import/);
  expect(within(screen.getByLabelText("Recent imports")).getAllByText("3 repeated rows left out")).toHaveLength(1); // on the latest import only
  expect(await screen.findByLabelText("Recent pushes")).toHaveTextContent("Nothing pushed yet.");
});

const profile = {
  table: "shop.t", rows_total: 900000, rows_profiled: 200000, sampled: true, sample_limit: 200000, seconds_limit: 20, timed_out: false,
  columns: [
    { name: "n", type: "long", nulls: 20000, null_share: 0.1, distinct: 1234, min: "1", max: "99", top: [] },
    { name: "s", type: "string", nulls: 0, null_share: 0, distinct: 3, min: "a", max: "c", top: [{ value: "a", count: 5 }, { value: "b", count: 2 }] },
  ],
};

test("a profile is computed on demand and says when it only looked at a sample", async () => {
  const f = routes({ "GET /api/v1/tables/shop.t/profile": profile });
  render(<ProfilePanel name="shop.t" />);
  expect(f).not.toHaveBeenCalled(); // nothing runs until asked
  await userEvent.click(screen.getByRole("button", { name: "Profile this data set" }));
  expect(await screen.findByText(/Sampled: the first 200,000 of 900,000 rows/)).toBeInTheDocument();
  const row = screen.getByRole("row", { name: /^n whole number/ });
  expect(within(row).getByText("10.0%")).toBeInTheDocument();
  expect(within(row).getByText("1,234")).toBeInTheDocument();
  expect(within(screen.getByRole("row", { name: /^s text/ })).getByText("a (5), b (2)")).toBeInTheDocument();
});

test("a profile that ran out of time says which columns are missing", async () => {
  routes({ "GET /api/v1/tables/shop.t/profile": { ...profile, sampled: false, timed_out: true, columns: [{ ...profile.columns[0] }, { ...profile.columns[1], unfinished: true, distinct: null }] } });
  render(<ProfilePanel name="shop.t" />);
  await userEvent.click(screen.getByRole("button", { name: "Profile this data set" }));
  expect(await screen.findByText(/Stopped after 20 seconds/)).toBeInTheDocument();
});

const snaps = [1, 2, 3].map((i) => ({ snapshot_id: String(i), timestamp_ms: 1700000000000 + i * 1000, operation: "append", added_records: i, deleted_records: 0, total_records: i * 2 }));
const diffBody = {
  table: "shop.t", from: "1", to: "3", rows_from: 2, rows_to: 6, exact: true, added: 4, deleted: 1, columns: ["id"], note: null,
  added_sample: [["7"], ["8"]], deleted_sample: [["2"]],
  schema: { added: [{ name: "b", type: "string" }], dropped: [], renamed: [{ from: "x", to: "y" }], retyped: [{ name: "a", from: "int", to: "long" }] },
};

test("versions: open the rows of an old one, query it, and compare two; no engine ids are shown", async () => {
  const f = routes({
    "GET /api/v1/tables/shop.t/sample": { columns: ["id"], rows: [[1], [2]], snapshot_id: 1 },
    "GET /api/v1/tables/shop.t/diff": diffBody,
  });
  const go = vi.fn();
  render(<Versions name="shop.t" snapshots={snaps} go={go} />);
  expect(screen.getByRole("table", { name: "Versions" })).not.toHaveTextContent(/snapshot/i);
  await userEvent.click(screen.getByRole("button", { name: "Rows of version 1" }));
  expect(await screen.findByRole("heading", { name: "Rows of version 1" })).toBeInTheDocument();
  expect(String(f.mock.calls.find((c) => String(c[0]).includes("/sample"))![0])).toContain("snapshot_id=1");
  await userEvent.click(screen.getByRole("button", { name: "Query version 2" }));
  expect(go).toHaveBeenCalledWith("/queries?table=shop.t&snapshot=2");
  expect(screen.getByRole("button", { name: "Compare the two selected" })).toBeDisabled();
  await userEvent.click(screen.getByLabelText("Compare version 3"));
  await userEvent.click(screen.getByLabelText("Compare version 1"));
  await userEvent.click(screen.getByRole("button", { name: "Compare the two selected" }));
  const sec = await screen.findByLabelText("Changes between versions");
  expect(within(sec).getByRole("heading", { level: 3 })).toHaveTextContent("Version 1 → version 3");
  expect(String(f.mock.calls.find((c) => String(c[0]).includes("/diff"))![0])).toContain("from_snapshot=1&to_snapshot=3"); // oldest first
  expect(within(sec).getByText(/4 added/)).toBeInTheDocument();
  expect(within(sec).getByText(/1 removed/)).toBeInTheDocument();
  const schema = within(sec).getByLabelText("Column changes");
  expect(within(schema).getByText(/added column/)).toHaveTextContent("b");
  expect(within(schema).getByText(/renamed/)).toHaveTextContent("x to y");
  expect(within(schema).getByText(/changed type/)).toHaveTextContent("int to long");
  expect(within(sec).getByRole("table", { name: "Rows added (sample)" }, ) ?? null).toBeTruthy();
});

test("opening Queries from an earlier version reads that version and says so", async () => {
  const f = routes({ "GET /api/v1/explore": bigExplore(1, 1), "GET /api/v1/queries": [], "POST /api/v1/query": { columns: ["n"], rows: [[3]], truncated: false } });
  render(<SqlView search="?table=db0.t0&snapshot=42" />);
  expect(await screen.findByRole("note")).toHaveTextContent("an earlier version of db0.t0");
  expect(screen.getByRole("tab", { name: "db0.t0 (earlier version)" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByRole("cell", { name: "3" });
  const body = JSON.parse(String((f.mock.calls.find((c) => String(c[0]).endsWith("/api/v1/query"))![1] as RequestInit).body));
  expect(body.as_of).toEqual({ "db0.t0": "42" });
  await userEvent.click(screen.getByRole("button", { name: "Use current data" }));
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  await waitFor(() => expect(f.mock.calls.filter((c) => String(c[0]).endsWith("/api/v1/query")).length).toBe(2));
  const second = JSON.parse(String((f.mock.calls.filter((c) => String(c[0]).endsWith("/api/v1/query"))[1][1] as RequestInit).body));
  expect(second.as_of).toBeUndefined();
});

test("saved queries: save with a name, refuse a taken name until replace is chosen, open in a tab, delete", async () => {
  let list: unknown[] = [];
  let taken = false;
  routes({
    "GET /api/v1/explore": bigExplore(1, 1),
    "GET /api/v1/queries": () => list,
    "POST /api/v1/queries": (_u: string, init?: RequestInit) => {
      const b = JSON.parse(String(init?.body));
      if (taken && !b.overwrite) throw Object.assign(new Error("exists"), {});
      list = [{ id: 1, name: b.name, sql: b.sql, namespace: b.namespace, created_at: "", updated_at: "" }];
      return list[0];
    },
    "DELETE /api/v1/queries/1": () => ((list = []), { deleted: 1 }),
  });
  render(<SqlView />);
  await userEvent.type(await screen.findByLabelText("SQL query"), "select 42");
  expect(within(screen.getByLabelText("Saved queries")).getByText(/Nothing saved yet/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Save…" }));
  await userEvent.type(screen.getByLabelText("Save this query as"), "Answer");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  const open = await screen.findByRole("button", { name: "Open saved query Answer" });
  expect(within(screen.getByRole("group", { name: "Other saved queries" })).getByText("Answer")).toBeInTheDocument();
  await userEvent.click(open);
  expect(screen.getAllByRole("tab")).toHaveLength(2);
  expect(screen.getByLabelText("SQL query")).toHaveValue("select 42");
  await userEvent.click(screen.getByRole("button", { name: "Delete saved query Answer" }));
  await userEvent.click(screen.getByRole("button", { name: "Delete" })); // asked first
  await waitFor(() => expect(screen.getByText(/Nothing saved yet/)).toBeInTheDocument());
});

test("a taken saved-query name is refused with the server's words, and Replace sends overwrite", async () => {
  const f = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.endsWith("/explore")) return { ok: true, status: 200, statusText: "OK", json: async () => bigExplore(1, 1) };
    if (u.endsWith("/queries") && init?.method === "POST") {
      const b = JSON.parse(String(init.body));
      return b.overwrite
        ? { ok: true, status: 200, statusText: "OK", json: async () => ({ id: 1, name: b.name, sql: b.sql, namespace: "", created_at: "", updated_at: "" }) }
        : { ok: false, status: 400, statusText: "bad", json: async () => ({ detail: "a query named 'A' exists already: choose another name, or replace it" }) };
    }
    return { ok: true, status: 200, statusText: "OK", json: async () => [] };
  });
  vi.stubGlobal("fetch", f);
  render(<SqlView />);
  await userEvent.type(await screen.findByLabelText("SQL query"), "select 1");
  await userEvent.click(screen.getByRole("button", { name: "Save…" }));
  await userEvent.type(screen.getByLabelText("Save this query as"), "A");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("exists already");
  await userEvent.click(screen.getByRole("button", { name: "Replace the saved one" }));
  await waitFor(() => expect(f.mock.calls.some((c) => c[1]?.method === "POST" && JSON.parse(String(c[1].body)).overwrite === true)).toBe(true));
});

// ---- charts

const result = {
  columns: ["month", "sales", "cost", "note"],
  rows: [["jan", 10, 4, "a"], ["feb", 25, 9, "b"], ["mar", null, 7, "c"], ["apr", "40", 12, "d"]],
  truncated: false,
};

test("chart points: numbers only on Y, rows without one are counted, a scatter needs numbers on X", () => {
  const bar = points(result, "month", "sales", "bar");
  expect(bar.pts.map((p) => [p.label, p.y])).toEqual([["jan", 10], ["feb", 25], ["apr", 40]]);
  expect(bar.skipped).toBe(1);
  const sc = points(result, "cost", "sales", "scatter");
  expect(sc.pts.map((p) => [p.x, p.y])).toEqual([[4, 10], [9, 25], [12, 40]]);
  const none = points(result, "month", "sales", "scatter");
  expect(none.pts).toHaveLength(0);
});

test("a chart never draws more than 2000 points and says how many it left out", () => {
  const big = { columns: ["i", "v"], rows: Array.from({ length: 5000 }, (_, i) => [i, i]), truncated: false };
  const r = points(big, "i", "v", "line");
  expect(r.pts).toHaveLength(2000);
  expect(r.skipped).toBe(3000);
});

test("exact amounts come as text: their type makes them numbers, right aligned and charted; a code made of digits is not", () => {
  const money = {
    columns: ["day", "total", "zip"],
    types: ["date", "decimal(18,2)", "string"],
    rows: [["2026-10-01", "1234.50", "02134"], ["2026-10-02", "10.00", "10001"]],
    truncated: false,
  };
  render(<Chart result={money} />);
  expect(screen.getByRole("img", { name: /bar chart of total by day, 2 points/ })).toBeInTheDocument();
  expect(within(screen.getByLabelText("Y")).queryByRole("option", { name: "zip" })).toBeNull();
  expect(points(money, "day", "total", "bar").pts.map((p) => p.y)).toEqual([1234.5, 10]);
  render(<DataTable caption="Money" columns={money.columns} types={money.types} rows={money.rows} />);
  const cells = within(screen.getByRole("table", { name: "Money" })).getAllByRole("cell");
  // the amounts by their type; the days because dates are right aligned too; the zip codes stay text
  expect(cells.map((c) => c.className)).toEqual(["num", "num", "", "num", "num", ""]);
  expect(cells[1]).toHaveTextContent("1234.50"); // as exact as it came
});

test("ticks are round numbers inside the range", () => {
  expect(ticks(0, 100)).toEqual([0, 20, 40, 60, 80, 100]);
  expect(ticks(3, 3)).toEqual([3]);
  expect(ticks(0, 1).every((t) => t >= 0 && t <= 1)).toBe(true);
});

test("the chart draws bars, a line or a scatter for the chosen columns, and the table stays", async () => {
  render(<Chart result={result} />);
  expect(screen.getByRole("img", { name: /bar chart of sales by month, 3 points/ })).toBeInTheDocument();
  expect(document.querySelectorAll("rect[data-point]")).toHaveLength(3);
  expect(screen.getByRole("note")).toHaveTextContent("1 of 4 rows are not drawn");
  await userEvent.selectOptions(screen.getByLabelText("Chart type"), "line");
  expect(document.querySelectorAll("circle[data-point]")).toHaveLength(3);
  expect(document.querySelector("polyline")).not.toBeNull();
  await userEvent.selectOptions(screen.getByLabelText("Chart type"), "scatter");
  await userEvent.selectOptions(screen.getByLabelText("X"), "cost");
  expect(screen.getByRole("img", { name: /scatter chart of sales by cost/ })).toBeInTheDocument();
  await userEvent.selectOptions(screen.getByLabelText("Y"), "cost");
  expect(screen.getByRole("img", { name: /scatter chart of cost by cost/ })).toBeInTheDocument();
});

test("the SQL result stays a table with a chart on request", async () => {
  routes({ "GET /api/v1/explore": bigExplore(1, 1), "GET /api/v1/queries": [], "POST /api/v1/query": result });
  render(<SqlView />);
  await userEvent.type(await screen.findByLabelText("SQL query"), "select 1");
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByRole("cell", { name: "jan" });
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Chart this result" }));
  expect(screen.getByRole("img", { name: /chart/ })).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "jan" })).toBeInTheDocument(); // still usable without it
});

test("a result with no number says there is nothing to chart", () => {
  render(<Chart result={{ columns: ["a"], rows: [["x"]], truncated: false }} />);
  expect(screen.getByText(/no numeric column/)).toBeInTheDocument();
});

test("Home: a problem's file links straight to it in Folders, and counts say 1 folder, 1 data set, 1 row", async () => {
  routes({ "GET /api/v1/overview": { ...overview, counts: { namespaces: 1, tables: 1, rows: 1, size_bytes: 10, sources: 1 }, recent_imports: [{ table: "a.t", path: "/d/a.csv", member: "", rows: 1, at: "2026-12-03T10:00:00+00:00" }] } });
  const go = vi.fn();
  render(<Home go={go} />);
  const counts = await screen.findByLabelText("Counts");
  expect(within(counts).getByText("folder")).toBeInTheDocument();
  expect(within(counts).getByText("data set")).toBeInTheDocument();
  expect(within(counts).getByText("row")).toBeInTheDocument();
  expect(within(screen.getByLabelText("Recent imports")).getByRole("row", { name: /a\.t 1 / })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("link", { name: "Open bad.csv in Folders" }));
  expect(go).toHaveBeenCalledWith("/data/folders?source=2");
});

test("saving a query from an earlier version says the version is not kept", async () => {
  routes({ "GET /api/v1/explore": bigExplore(1, 1), "GET /api/v1/queries": [], "POST /api/v1/queries": { id: 1, name: "old", sql: "select 1", namespace: "db0", created_at: "", updated_at: "" } });
  render(<SqlView search="?table=db0.t0&snapshot=42" />);
  await userEvent.click(await screen.findByRole("button", { name: "Save…" }));
  expect(screen.getAllByRole("note").some((n) => /keeps only the SQL/.test(n.textContent ?? ""))).toBe(true); // before saving
  await userEvent.type(screen.getByLabelText("Save this query as"), "old");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText(/without the earlier version: opened later it reads the current data/)).toBeInTheDocument();
});
