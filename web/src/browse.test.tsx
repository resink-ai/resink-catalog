import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { App } from "./App";
import { SqlView } from "./SqlView";
import { TableDetail, TablesView } from "./TablesView";
import { bigExplore, routes } from "./test-utils";
import { matchTable, Tree } from "./Tree";

afterEach(() => vi.unstubAllGlobals());

const details = {
  namespace: "shop", table: "orders", size_bytes: 123456, data_files: 2, location: "file:///home/x/shop/orders",
  metadata_location: "m", format: "Iceberg v2, PARQUET", created_ms: 1700000000000, last_updated_ms: 1700000100000,
  last_import: "2026-12-01T10:00:00+00:00",
  sources: [{ id: 3, path: "/data/orders.csv", member: "", format: "csv", status: "imported", last_import: null, root_id: 1 }],
};
const info = {
  name: "shop.orders", push_ready: true, tags: [], notes_total: 0, notes_next: null, notes: [], push_blockers: [], location: "x",
  schema: [{ name: "id", type: "long", required: false }], snapshots: [], details,
};

test("the tree groups tables by namespace, collapsed, and shows the counts", async () => {
  const go = vi.fn();
  render(<Tree data={bigExplore(30, 14)} selected={null} go={go} />);
  expect(screen.getByRole("status")).toHaveTextContent("420 tables in 30 namespaces");
  expect(screen.getAllByRole("treeitem", { expanded: false })).toHaveLength(30); // nothing expanded: 30 rows, not 420
  await userEvent.click(screen.getByRole("button", { name: "db2, 14 tables" }));
  await userEvent.click(screen.getByRole("link", { name: "t3" }));
  expect(go).toHaveBeenCalledWith("/tables/db2.t3");
});

test("a table expands to its columns", async () => {
  render(<Tree data={bigExplore(1, 3)} selected="db0.t1" go={() => {}} />);
  await userEvent.click(screen.getByRole("button", { name: "Show columns of db0.t1" }));
  expect(screen.getByText("col1")).toBeInTheDocument();
  expect(screen.getByText("string", { exact: false })).toBeInTheDocument();
});

test("search finds a table by its name, a column, a tag or a note and says why", async () => {
  render(<Tree data={bigExplore(30, 14)} selected={null} go={() => {}} />);
  const box = screen.getByLabelText("Search tables, columns, tags and notes");
  await userEvent.type(box, "customer_email");
  expect(screen.getByRole("status")).toHaveTextContent("30 of 420 tables match");
  expect(screen.getAllByText(/matches column customer_email/)).toHaveLength(30);
  await userEvent.clear(box);
  await userEvent.type(box, "finance");
  expect(screen.getAllByText(/matches tag finance/)).toHaveLength(30);
  await userEvent.clear(box);
  await userEvent.type(box, "revenue euros");
  expect(screen.getAllByText(/matches note/).length).toBeGreaterThan(0);
  await userEvent.clear(box);
  await userEvent.type(box, "db7.t1");
  expect(screen.getByRole("link", { name: "t1" })).toBeInTheDocument();
  await userEvent.clear(box);
  await userEvent.type(box, "zzz-nothing");
  expect(screen.getByText(/No table matches/)).toBeInTheDocument();
});

test("every search word must match something", () => {
  const t = bigExplore(1, 8).namespaces[0].tables[7];
  expect(matchTable(t, ["quarterly", "id"])).toEqual(["note", "column id"]);
  expect(matchTable(t, ["quarterly", "nope"])).toBeNull();
});

test("a search that matches everything still renders a bounded list", async () => {
  render(<Tree data={bigExplore(30, 30)} selected={null} go={() => {}} />);
  await userEvent.type(screen.getByLabelText("Search tables, columns, tags and notes"), "id");
  expect(screen.getAllByRole("link").length).toBeLessThanOrEqual(300);
  expect(screen.getByText(/Showing the first 300/)).toBeInTheDocument();
});

test("the Tables page shows the tree and a table's page; narrow screens get a way back", async () => {
  routes({ "GET /api/v1/explore": bigExplore(2, 2), "GET /api/v1/tables/db0.t0": { ...info, name: "db0.t0" } });
  const go = vi.fn();
  render(<TablesView selected="db0.t0" go={go} />);
  expect(await screen.findByRole("heading", { name: /db0.t0/ })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "← All tables" }));
  expect(go).toHaveBeenCalledWith("/tables");
  expect(document.querySelector(".split")).toHaveClass("has-selection"); // CSS hides the tree below 800 px
});

test("Details tab: size, files, location, format, dates and a link from each source to Folders", async () => {
  routes({ "GET /api/v1/tables/shop.orders": info });
  const go = vi.fn();
  render(<TableDetail name="shop.orders" go={go} />);
  await userEvent.click(await screen.findByRole("tab", { name: "Details" }));
  const d = screen.getByLabelText("Details");
  expect(within(d).getByText(/120.6 KB|121 KB|120 KB/)).toBeInTheDocument();
  expect(within(d).getByText("2")).toBeInTheDocument();
  expect(within(d).getByText("file:///home/x/shop/orders")).toBeInTheDocument();
  expect(within(d).getByText("Iceberg v2, PARQUET")).toBeInTheDocument();
  expect(within(d).getByText("shop")).toBeInTheDocument();
  expect(screen.getByText("/data/orders.csv")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("link", { name: "Open in Folders" }));
  expect(go).toHaveBeenCalledWith("/folders");
});

test("Query this table opens the SQL page with the table's namespace and a starter query", async () => {
  routes({ "GET /api/v1/tables/shop.orders": info });
  const go = vi.fn();
  const { unmount } = render(<TableDetail name="shop.orders" go={go} />);
  await userEvent.click(await screen.findByRole("button", { name: "Query this table" }));
  expect(go).toHaveBeenCalledWith("/sql?table=shop.orders");
  unmount();
  routes({ "GET /api/v1/tables": [{ name: "shop.orders", columns: [], snapshots: 1, rows: 4, tags: [] }, { name: "hr.people", columns: [], snapshots: 1, rows: 1, tags: [] }] });
  render(<SqlView search="?table=shop.orders" />);
  expect(screen.getByLabelText("SQL query")).toHaveValue('select * from "orders" limit 100');
  expect(await screen.findByLabelText("Default namespace")).toHaveValue("shop");
});

test("the app routes /tables/<name>", async () => {
  routes({ "GET /api/v1/explore": bigExplore(1, 1), "GET /api/v1/tables/db0.t0": { ...info, name: "db0.t0" } });
  history.pushState(null, "", "/tables/db0.t0");
  render(<App />);
  expect(await screen.findByRole("heading", { name: /db0.t0/ })).toBeInTheDocument();
  history.pushState(null, "", "/");
});

test("opening the token link in a tab that already shows the page loads the token and reloads", async () => {
  const { getToken, resetToken, watchTokenLinks } = await import("./token");
  resetToken();
  sessionStorage.clear();
  const reload = vi.fn();
  const stop = watchTokenLinks(reload);
  history.pushState(null, "", "/#token=fresh-token");
  window.dispatchEvent(new HashChangeEvent("hashchange"));
  expect(getToken()).toBe("fresh-token");
  expect(location.hash).toBe(""); // the token is out of the address bar
  expect(reload).toHaveBeenCalledOnce();
  window.dispatchEvent(new HashChangeEvent("hashchange")); // no token in the fragment now: nothing happens
  expect(reload).toHaveBeenCalledOnce();
  stop();
  resetToken();
});
