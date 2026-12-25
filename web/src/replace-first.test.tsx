import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { FoldersView, intoWords, SourceReview } from "./FoldersView";

type Route = (url: string, init?: RequestInit) => unknown;
function routes(map: Record<string, Route | unknown>) {
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url.split("?")[0]}`;
    if (!(key in map)) return { ok: false, status: 404, statusText: "nf", json: async () => ({ detail: `no route ${key}` }) };
    if (key === "POST /api/v1/roots" && map[key] === "not a folder")
      return { ok: false, status: 400, statusText: "Bad Request", json: async () => ({ detail: "not a folder: /d/x.csv" }) };
    const v = map[key];
    const body = typeof v === "function" ? (v as Route)(url, init) : v;
    return { ok: true, status: 200, statusText: "OK", json: async () => body };
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}
afterEach(() => vi.unstubAllGlobals());

const root = { id: 1, path: "/d", name: "d", last_scan: null, counts: { changed: 1 } };
const orders = { id: 5, root_id: 1, path: "/d/orders.csv", member: "", format: "csv", target_table: "shop.orders", mode: "overwrite", status: "changed", error: null, rows: 3, column_types: {} };
const imported = [{ source_id: 5, path: "/d/orders.csv", table: "shop.orders", outcome: "updated", rows: 4, error: null, notes: [], question: null }];
const imports = (f: ReturnType<typeof routes>) => f.mock.calls.filter((c) => String(c[0]).endsWith("/sources/import"));

test("the Review panel says first what the import does to the data set", () => {
  expect(intoWords({ table: "shop.orders", mode: "overwrite", exists: false, rows: 0 }, 3)).toBe("New data set shop.orders");
  expect(intoWords({ table: "shop.orders", mode: "overwrite", exists: true, rows: 3 }, 4)).toBe("Replaces the 3 rows of shop.orders with 4. The earlier version is kept.");
  expect(intoWords({ table: "exports.sales", mode: "append", exists: true, rows: 2 }, 1)).toBe("Adds 1 row to exports.sales, which has 2.");
});

test("Import N files shows a replacement once, with Replace and Cancel; Cancel imports nothing", async () => {
  const f = routes({
    "GET /api/v1/roots": [root],
    "GET /api/v1/sources": [orders],
    "POST /api/v1/sources/replacements": [{ source_id: 5, path: "/d/orders.csv", member: "", table: "shop.orders", rows: 3 }],
    "POST /api/v1/sources/import": imported,
  });
  render(<FoldersView go={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: /^Import 1 file/ }));
  const ask = await screen.findByRole("alertdialog", { name: "Replace data" });
  expect(ask).toHaveTextContent("orders.csv replaces the 3 rows of shop.orders. The earlier version is kept.");
  expect(imports(f)).toHaveLength(0);
  await userEvent.click(within(ask).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(imports(f)).toHaveLength(0);
  await userEvent.click(screen.getByRole("button", { name: /^Import 1 file/ }));
  await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Replace" }));
  await waitFor(() => expect(imports(f)).toHaveLength(1));
  expect(JSON.parse(String(imports(f)[0][1]?.body))).toEqual({ root: "/d" });
  expect(await screen.findByRole("status")).toHaveTextContent("1 imported, 0 failed.");
});

test("a new data set needs no extra click", async () => {
  const f = routes({
    "GET /api/v1/roots": [root],
    "GET /api/v1/sources": [{ ...orders, status: "proposed", rows: null }],
    "POST /api/v1/sources/replacements": [],
    "POST /api/v1/sources/import": [{ ...imported[0], outcome: "created", rows: 3 }],
  });
  render(<FoldersView go={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: /^Import 1 file/ }));
  await waitFor(() => expect(imports(f)).toHaveLength(1));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
});

test("Cancel in the Review panel throws type changes away and saves nothing", async () => {
  const preview = (type: string) => ({
    source: orders,
    columns: [{ name: "customer_id", inferred: "long", type }],
    rows: [{ customer_id: type === "string" ? "1" : 1 }],
    total_rows: 4,
    error: null,
    into: { table: "shop.orders", mode: "overwrite", exists: true, rows: 3 },
  });
  const f = routes({
    "GET /api/v1/sources/5/preview": preview("long"),
    "POST /api/v1/sources/5/preview": (_u: string, init?: RequestInit) => preview(JSON.parse(String(init?.body)).column_types.customer_id ?? "long"),
  });
  const cancel = vi.fn();
  render(<SourceReview source={orders} onDone={() => {}} onCancel={cancel} />);
  expect(await screen.findByText("Replaces the 3 rows of shop.orders with 4. The earlier version is kept.")).toBeInTheDocument();
  await userEvent.selectOptions(screen.getByLabelText("Type of customer_id"), "string");
  await waitFor(() => expect(screen.getByLabelText("Type of customer_id")).toHaveValue("string"));
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(cancel).toHaveBeenCalled();
  expect(f.mock.calls.filter((c) => c[1]?.method === "POST" && !String(c[0]).endsWith("/preview"))).toHaveLength(0);
});

test("a file dropped on Folders that would replace rows asks first; a new one is imported at once", async () => {
  const f = routes({
    "GET /api/v1/roots": [],
    "GET /api/v1/sources": [],
    "GET /api/v1/sample": { present: true },
    "POST /api/v1/roots": "not a folder",
    "POST /api/v1/sources/replacements": (_u: string, init?: RequestInit) =>
      JSON.parse(String(init?.body)).file === "/d/orders.csv" ? [{ source_id: 5, path: "/d/orders.csv", member: "", table: "shop.orders", rows: 3 }] : [],
    "POST /api/v1/sources/import": (_u: string, init?: RequestInit) => [{ ...imported[0], path: JSON.parse(String(init?.body)).file }],
  });
  render(<FoldersView go={() => {}} />);
  await screen.findByText(/No folders added yet/);
  window.dispatchEvent(new CustomEvent("resink:paths-dropped", { detail: ["/d/orders.csv"] }));
  const ask = await screen.findByRole("alertdialog", { name: "Replace data" });
  expect(ask).toHaveTextContent("orders.csv replaces the 3 rows of shop.orders. The earlier version is kept.");
  expect(imports(f)).toHaveLength(0);
  await userEvent.click(within(ask).getByRole("button", { name: "Replace" }));
  await waitFor(() => expect(imports(f)).toHaveLength(1));
  expect(JSON.parse(String(imports(f)[0][1]?.body))).toEqual({ file: "/d/orders.csv" });

  window.dispatchEvent(new CustomEvent("resink:paths-dropped", { detail: ["/d/new.csv"] }));
  await waitFor(() => expect(imports(f)).toHaveLength(2));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
});
