import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ErrorNote } from "./components";
import { FoldersView } from "./FoldersView";
import { emptyWords } from "./SqlView";

type Route = (url: string, init?: RequestInit) => unknown;
function routes(map: Record<string, Route | unknown>, hold?: Promise<void>) {
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url.split("?")[0]}`;
    if (hold && key === "GET /api/v1/roots") await hold;
    if (!(key in map)) return { ok: false, status: 404, statusText: "nf", json: async () => ({ detail: `no route ${key}` }) };
    const v = map[key];
    const body = typeof v === "function" ? (v as Route)(url, init) : v;
    return { ok: true, status: 200, statusText: "OK", json: async () => body };
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}
afterEach(() => vi.unstubAllGlobals());

const MISFIT = 'orders.csv, line 3: "abc" is not an amount (amount_usd). shop.orders is kept as it was. Correct the file and import again.';

test("an error says it in a plain sentence; the engine's own words are only under Details", async () => {
  render(<ErrorNote error={'orders.csv could not be read as a CSV file.\nDetails: Invalid Input Error: Error when sniffing file "orders.csv".'} />);
  const alert = screen.getByRole("alert");
  expect(alert).toHaveTextContent("orders.csv could not be read as a CSV file.");
  const details = alert.querySelector("details")!;
  expect(details).not.toHaveAttribute("open");
  expect(within(details as HTMLElement).getByText("Details")).toBeInTheDocument();
  expect(details).toHaveTextContent("Invalid Input Error");
});

test("Folders says Loading while it loads, never that no folder is added", async () => {
  let release = () => {};
  const hold = new Promise<void>((r) => (release = r));
  routes({ "GET /api/v1/roots": [], "GET /api/v1/sources": [] }, hold);
  render(<FoldersView go={() => {}} />);
  expect(screen.getByText("Loading…")).toBeInTheDocument();
  expect(screen.queryByText(/No folders added yet/)).not.toBeInTheDocument();
  release();
  expect(await screen.findByText(/No folders added yet/)).toBeInTheDocument();
});

const root = { id: 1, path: "/d", name: "d", last_scan: null, counts: { imported: 1 } };
const source = (over: Record<string, unknown>) => ({
  id: 5, root_id: 1, path: "/d/orders.csv", format: "csv", target_table: "shop.orders", mode: "overwrite",
  status: "imported", error: null, rows: 3, column_types: {}, question: null, ...over,
});

test("a value that does not fit says the line, keeps the data set and never advises deleting it", async () => {
  routes({
    "GET /api/v1/roots": [root],
    "GET /api/v1/sources": [source({ status: "error", error: MISFIT })],
  });
  render(<FoldersView go={() => {}} />);
  expect(await screen.findByText(MISFIT)).toBeInTheDocument();
  expect(screen.getAllByText("Not imported").length).toBeGreaterThan(0);
  expect(document.body).not.toHaveTextContent(/delete|drop/i);
});

test("the same file again says Already up to date, not that it was imported", async () => {
  routes({
    "GET /api/v1/roots": [root],
    "GET /api/v1/sources": [source({ changed_since_import: true })],
    "POST /api/v1/sources/replacements": [],
    "POST /api/v1/sources/import": [{ source_id: 5, path: "/d/orders.csv", table: "shop.orders", outcome: "unchanged", rows: 3, error: null, notes: [], question: null }],
  });
  render(<FoldersView go={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: "Import orders.csv again" }));
  expect(await screen.findByRole("status")).toHaveTextContent(/^Already up to date\.$/);
});

test("no row: an empty data set says so; a filter without a hit says No row matches", () => {
  expect(emptyWords([])).toBe("No row matches.");
  expect(emptyWords(["shop.orders"])).toBe("shop.orders has no rows. Its file had only column names.");
});
