import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Home } from "./Home";
import { SampleCard, sampleQueries } from "./SampleCard";
import { Welcome } from "./Welcome";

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

const present = { present: true, namespace: "sample_orders", name: "Sample orders", folder: "/h/sample/sample_orders", tables: ["sample_orders.customers", "sample_orders.orders"], next_loaded: false };
const q = sampleQueries("sample_orders");
const v1 = { snapshot_id: "11", timestamp_ms: 1, operation: "append", added_records: 3, deleted_records: 0, total_records: 3 };
const v2 = { snapshot_id: "13", timestamp_ms: 2, operation: "overwrite", added_records: 4, deleted_records: 3, total_records: 4 };

/** The engine's answers to the card's queries: before the next export, after it, and as of the earlier version. */
function shop() {
  let next = false;
  const f = routes({
    "GET /api/v1/sample": () => ({ ...present, next_loaded: next }),
    "POST /api/v1/sample/next": () => {
      next = true;
      return [{ source_id: 2, path: "/h/sample/sample_orders/orders.csv", table: "sample_orders.orders", outcome: "updated", rows: 4, error: null }];
    },
    "GET /api/v1/tables/sample_orders.orders": () => ({ name: "sample_orders.orders", snapshots: next ? [v1, v2] : [v1] }),
    "POST /api/v1/query": (_u: string, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body));
      const old = body.as_of?.["sample_orders.orders"] === "11";
      if (body.sql === q.total) return { columns: ["orders", "total"], rows: [next && !old ? [4, "10.00"] : [3, "6.00"]], truncated: false };
      return { columns: ["name", "total"], rows: next ? [["North", "3.00"], ["South", "7.00"]] : [["North", "3.00"], ["South", "3.00"]], truncated: false };
    },
    "DELETE /api/v1/sample": { removed: present.tables, kept: [], name: "Sample orders" },
  });
  return f;
}

test("the first screen says where the data is kept, that nothing is uploaded, and what goes to Anthropic", async () => {
  routes({
    "GET /api/v1/backup": { last: null, set_aside: [], home: "/home/me/.resink-catalog" },
    "GET /api/v1/connect/claude": { state: "connected" },
  });
  render(<Welcome go={() => {}} />);
  const where = await screen.findByLabelText("Where your data is");
  await waitFor(() => expect(where).toHaveTextContent("Your data sets are kept in /home/me/.resink-catalog on this computer. Nothing is uploaded. What Claude reads goes to Anthropic."));
  expect(screen.getByRole("button", { name: "Try with sample orders" })).toBeInTheDocument();
  expect(screen.getByText(/Two small files that come with the app: 2 customers and 3 orders\./)).toBeInTheDocument();
});

test("without Claude connected, the first screen does not mention Anthropic", async () => {
  routes({ "GET /api/v1/backup": { last: null, set_aside: [], home: "/h" }, "GET /api/v1/connect/claude": { state: "not_connected" } });
  render(<Welcome go={() => {}} />);
  await waitFor(() => expect(screen.getByLabelText("Where your data is")).toHaveTextContent("Your data sets are kept in /h on this computer. Nothing is uploaded."));
  expect(screen.getByLabelText("Where your data is")).not.toHaveTextContent(/Anthropic/);
});

test("the three steps show numbers from the queries that ran, with their SQL and Open in Queries", async () => {
  const f = shop();
  const go = vi.fn();
  render(<SampleCard go={go} />);
  const card = await screen.findByRole("region", { name: "Sample orders" });
  await userEvent.click(within(card).getByRole("button", { name: "Show the total" }));
  expect(await within(card).findByText("3 orders, 6.00 USD in all.")).toBeInTheDocument();
  expect(within(card).getByText("By customer: North 3.00, South 3.00 USD")).toBeInTheDocument();
  expect(within(card).getByText(q.total)).toBeInTheDocument();
  await userEvent.click(within(card).getAllByRole("link", { name: "Open in Queries" })[0]);
  expect(go.mock.calls[0][0]).toContain("/queries?sql=");
  expect(within(card).getByRole("button", { name: "Open the earlier version" })).toBeDisabled();

  await userEvent.click(within(card).getByRole("button", { name: "Load the next export" }));
  expect(await within(card).findByText("Replaced: 3 rows, now 4. The total is now 10.00 USD.")).toBeInTheDocument();
  expect(within(card).getByText("By customer: North 3.00, South 7.00 USD")).toBeInTheDocument();

  await userEvent.click(within(card).getByRole("button", { name: "Open the earlier version" }));
  expect(await within(card).findByText("4 orders, 10.00 USD now; 3 orders, 6.00 USD in the earlier version.")).toBeInTheDocument();
  expect(within(card).getByText("Now try your own files")).toBeInTheDocument();
  await userEvent.click(within(card).getByRole("button", { name: "Add your files" }));
  expect(go).toHaveBeenLastCalledWith("/data/folders");
  expect(f.mock.calls.filter((c) => String(c[0]).endsWith("/api/v1/query")).length).toBeGreaterThanOrEqual(6);
});

test("Remove the sample asks first, and says only the sample is removed", async () => {
  const f = shop();
  render(<SampleCard go={() => {}} />);
  const card = await screen.findByRole("region", { name: "Sample orders" });
  await userEvent.click(within(card).getByRole("button", { name: "Remove the sample" }));
  const ask = within(card).getByRole("alertdialog", { name: "Remove the sample" });
  expect(ask).toHaveTextContent("Remove the sample? This deletes the folder Sample orders with its 2 data sets and their versions. Your own data is not touched.");
  await userEvent.click(within(ask).getByRole("button", { name: "Cancel" }));
  expect(f.mock.calls.some((c) => c[1]?.method === "DELETE")).toBe(false);
  await userEvent.click(within(card).getByRole("button", { name: "Remove the sample" }));
  await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Remove the sample" }));
  expect(await screen.findByRole("status")).toHaveTextContent("The sample is removed.");
});

test("a person's own data set in the sample's folder stays, and the message says so", async () => {
  routes({
    "GET /api/v1/sample": present,
    "DELETE /api/v1/sample": { removed: present.tables, kept: ["sample_orders.mine"], name: "Sample orders" },
  });
  render(<SampleCard go={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: "Remove the sample" }));
  await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Remove the sample" }));
  expect(await screen.findByRole("status")).toHaveTextContent("The sample is removed. Your data set sample_orders.mine in Sample orders stays.");
});

test("another name is shown when the person has a sample_orders of their own", async () => {
  routes({ "GET /api/v1/sample": { ...present, namespace: "sample_orders_2", name: "Sample orders 2" } });
  render(<SampleCard go={() => {}} />);
  expect(await screen.findByRole("heading", { name: "Sample orders 2" })).toBeInTheDocument();
  expect(screen.getByText(/a data set folder sample_orders of your own is already here; that one is not touched/)).toBeInTheDocument();
});

test("the sample never counts as needing attention on Home", async () => {
  shop();
  const f = globalThis.fetch as ReturnType<typeof vi.fn>;
  const base = f.getMockImplementation() as (url: string, init?: RequestInit) => Promise<unknown>;
  f.mockImplementation(async (url: string, init?: RequestInit) => {
    if (String(url).startsWith("/api/v1/overview"))
      return { ok: true, status: 200, statusText: "OK", json: async () => ({ counts: { namespaces: 1, tables: 2, rows: 5, size_bytes: 10, sources: 2 }, problems: [], recent_imports: [], recent_pushes: [] }) };
    if (String(url).startsWith("/api/v1/questions") || String(url).startsWith("/api/v1/sources")) return { ok: true, status: 200, statusText: "OK", json: async () => [] };
    return base(url, init);
  });
  render(<Home go={() => {}} />);
  expect(await screen.findByRole("region", { name: "Sample orders" })).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Everything is fine");
});
