import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Explore, SavedQuery } from "./api";
import { columnKinds, DataTable } from "./components";
import { lineAt, SqlView } from "./SqlView";
import { groupSaved, starters } from "./starters";
import { routes } from "./test-utils";

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

const table = (ns: string, t: string, rows: number, columns: [string, string][]) => ({
  name: `${ns}.${t}`, table: t, rows, columns: columns.map(([name, type]) => ({ name, type })), tags: [], notes: [],
});
const shop: Explore = {
  namespaces: [
    {
      name: "shop",
      tables: [
        table("shop", "orders", 1200, [["order_id", "long"], ["ordered_on", "date"], ["customer", "string"], ["amount", "decimal(10, 2)"], ["shipping", "double"]]),
        table("shop", "notes", 5, [["id", "long"], ["text", "string"]]),
      ],
    },
  ],
};

test("three starter queries are made from the person's own columns", () => {
  const s = starters(shop);
  expect(s.map((q) => q.title)).toEqual(["Rows per month in orders", "Top 10 customer by amount", "Totals in orders"]);
  expect(s[0].sql).toContain("date_trunc('month', ordered_on)");
  expect(s[0].sql).toContain("from shop.orders");
  expect(s[1].sql).toMatch(/select customer, sum\(amount\) as total_amount[\s\S]*limit 10/);
  expect(s[2].sql).toContain("count(*) as rows, sum(amount) as total_amount, sum(shipping) as total_shipping");
  expect(s[2].sql).not.toContain("order_id"); // an id is never added up
  expect(s.every((q) => q.namespace === "shop")).toBe(true);
});

test("a starter shows only when the columns fit it", () => {
  const plain: Explore = { namespaces: [{ name: "a", tables: [table("a", "people", 3, [["id", "long"], ["name", "string"]])] }] };
  expect(starters(plain)).toEqual([]);
  const dated: Explore = { namespaces: [{ name: "a", tables: [table("a", "log", 3, [["at", "timestamptz"], ["what", "string"]])] }] };
  expect(starters(dated).map((q) => q.title)).toEqual(["Rows per month in log"]);
  const empty: Explore = { namespaces: [{ name: "a", tables: [table("a", "log", 0, [["at", "date"], ["n", "double"]])] }] };
  expect(starters(empty)).toEqual([]); // nothing to count yet
});

const q = (id: number, name: string, sql: string, namespace = ""): SavedQuery => ({ id, name, sql, namespace, created_at: "", updated_at: "" });

test("saved queries are grouped by the folder they read, by name, with the rest last", () => {
  const groups = groupSaved([q(1, "Sales", "select * from shop.orders"), q(2, "All", "select 1"), q(3, "Albums", "select * from albums", "music"), q(4, "Big", 'select * from "Shop".orders')], ["shop", "music"]);
  expect(groups.map((g) => [g.folder, g.queries.map((x) => x.name)])).toEqual([["music", ["Albums"]], ["shop", ["Big", "Sales"]], [null, ["All"]]]);
});

test("numbers and dates are right-aligned, text and mixed columns are not", () => {
  const rows = [[1, "2026-01-02", "a", "2026-01-01T10:00:00", 1], [2.5, null, "b", "2026-02-01T11:30:00+01:00", "x"]];
  expect(columnKinds(["n", "d", "s", "t", "mixed"], rows)).toEqual(["num", "date", null, "date", null]);
  render(<DataTable columns={["n", "d", "s", "t", "mixed"]} rows={rows} />);
  expect(screen.getByRole("columnheader", { name: "d" })).toHaveClass("num");
  expect(screen.getByRole("cell", { name: "2026-01-01 10:00:00" })).toHaveClass("num");
  expect(screen.getByRole("cell", { name: "a" })).not.toHaveClass("num");
});

test("lineAt gives line, column and the line itself", () => {
  expect(lineAt("select id,\n  totl\nfrom t", 13)).toEqual({ line: 2, column: 3, text: "  totl" });
  expect(lineAt("select x", 7)).toEqual({ line: 1, column: 8, text: "select x" });
});

test("a failed query says where the problem is, and Show in the query puts the cursor there", async () => {
  routes({
    "GET /api/v1/explore": shop,
    "GET /api/v1/queries": [],
  });
  const fetchOk = globalThis.fetch;
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) =>
    String(url).endsWith("/api/v1/query")
      ? { ok: false, status: 400, statusText: "bad", json: async () => ({ detail: 'There is no column "totl" in this query. Did you mean "total"?', details: 'Binder Error: Referenced column "totl" not found in FROM clause!', position: 13 }) }
      : (fetchOk as (u: string, i?: RequestInit) => Promise<Response>)(url, init)));
  render(<SqlView />);
  const box = (await screen.findByLabelText("SQL query")) as HTMLTextAreaElement;
  await userEvent.click(box);
  await userEvent.paste("  select id,\n  totl\nfrom shop.orders");
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  expect(await screen.findByRole("alert")).toHaveTextContent('There is no column "totl" in this query. Did you mean "total"?');
  expect(screen.getByRole("alert")).not.toHaveTextContent("Binder Error"); // the engine's words are one click away
  const details = screen.getByText("Details").closest("details")!;
  expect(details).not.toHaveAttribute("open");
  expect(details).toHaveTextContent('Binder Error: Referenced column "totl" not found in FROM clause!');
  const where = screen.getByLabelText("Where the problem is");
  expect(where).toHaveTextContent("Line 2, column 3"); // counted in the editor, not in the trimmed text the engine got
  await userEvent.click(within(where).getByRole("button", { name: "Show in the query" }));
  expect(box.selectionStart).toBe(15);
});

test("a refusal with nothing more to say has no Details", async () => {
  routes({ "GET /api/v1/explore": shop, "GET /api/v1/queries": [] });
  const fetchOk = globalThis.fetch;
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) =>
    String(url).endsWith("/api/v1/query")
      ? { ok: false, status: 400, statusText: "bad", json: async () => ({ detail: "exactly one statement is allowed" }) }
      : (fetchOk as (u: string, i?: RequestInit) => Promise<Response>)(url, init)));
  render(<SqlView />);
  await userEvent.click(await screen.findByLabelText("SQL query"));
  await userEvent.paste("select 1; select 2");
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("exactly one statement is allowed");
  expect(screen.queryByText("Details")).not.toBeInTheDocument();
});

test("an empty query offers the starters, and one fills the editor", async () => {
  routes({ "GET /api/v1/explore": shop, "GET /api/v1/queries": [q(1, "Sales", "select * from shop.orders")] });
  render(<SqlView />);
  const start = await screen.findByRole("region", { name: "Start with" });
  await userEvent.click(within(start).getByRole("button", { name: "Totals in orders" }));
  expect(screen.getByLabelText("SQL query")).toHaveValue(starters(shop)[2].sql);
  expect(screen.queryByRole("region", { name: "Start with" })).not.toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Totals in orders" })).toBeInTheDocument();
  expect(within(screen.getByRole("group", { name: "About shop" })).getByRole("button", { name: "Open saved query Sales" })).toBeInTheDocument();
});
