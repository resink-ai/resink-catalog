import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { DROPPED } from "./desktop";
import { FoldersView } from "./FoldersView";
import { Home } from "./Home";
import { routes } from "./test-utils";

afterEach(() => {
  vi.unstubAllGlobals();
  delete window.resinkDesktop;
});

const empty = { counts: { namespaces: 0, tables: 0, rows: 0, size_bytes: 0, sources: 0 }, problems: [], recent_imports: [], recent_pushes: [] };
const file = (id: number, path: string, status = "proposed") => ({ id, root_id: 1, path, member: "", format: "csv", target_table: "d.x", mode: "overwrite", status, error: null, rows: null, column_types: {} });
const created = (path: string) => [{ source_id: 9, path, table: "d.one", outcome: "created", rows: 4, error: null }];

/** The desktop app's bridge, faked: `pickPath` answers with the next prepared path. */
function fakeDesktop(...answers: (string | null)[]) {
  const pickPath = vi.fn(async () => answers.shift() ?? null);
  window.resinkDesktop = { pickPath };
  return pickPath;
}

test("in the desktop app, Welcome opens the system's own window for a folder, and a cancel does nothing", async () => {
  const pick = fakeDesktop(null, "/d/exports");
  const fetch = routes({ "GET /api/v1/overview": empty, "GET /api/v1/questions": [], "POST /api/v1/roots": [file(1, "/d/exports/a.csv"), file(2, "/d/exports/b.csv")] });
  render(<Home go={() => {}} />);
  const folder = await screen.findByRole("button", { name: "Choose a folder" });
  expect(folder).toBeEnabled();
  expect(screen.getByRole("button", { name: "Choose a file" })).toBeEnabled();
  expect(screen.queryByLabelText("Folder or file on this computer")).not.toBeInTheDocument(); // typing is one click away
  await userEvent.click(folder); // cancelled
  expect(pick).toHaveBeenCalledWith("folder");
  expect(fetch.mock.calls.some(([u]) => String(u).includes("/roots"))).toBe(false);
  await userEvent.click(folder);
  expect(await screen.findByText(/2 files found\./)).toBeInTheDocument();
});

test("in the desktop app, a chosen file is imported at once", async () => {
  fakeDesktop("/d/one.csv");
  const fetch = routes({ "GET /api/v1/overview": empty, "GET /api/v1/questions": [], "POST /api/v1/sources/import": created("/d/one.csv") });
  render(<Home go={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: "Choose a file" }));
  expect(await screen.findByRole("region", { name: "What happened" })).toHaveTextContent("4 rows");
  const body = fetch.mock.calls.find(([u]) => String(u).endsWith("/sources/import"))![1]!.body;
  expect(JSON.parse(String(body))).toEqual({ file: "/d/one.csv" });
});

test("the path can still be typed in the desktop app", async () => {
  fakeDesktop();
  routes({ "GET /api/v1/overview": empty, "GET /api/v1/questions": [], "POST /api/v1/roots": [file(1, "/d/x/a.csv")] });
  render(<Home go={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: "Type a path instead" }));
  const field = screen.getByLabelText("Folder or file on this computer");
  expect(field).toHaveFocus();
  await userEvent.type(field, "/d/x{Enter}");
  expect(await screen.findByText(/1 file found\./)).toBeInTheDocument();
});

test("files dropped on Welcome are added: a folder is looked at, a file is imported", async () => {
  fakeDesktop();
  routes({
    "GET /api/v1/overview": empty,
    "GET /api/v1/questions": [],
    "POST /api/v1/roots": (_u: string, init?: RequestInit) => [file(1, `${JSON.parse(String(init?.body)).path}/a.csv`)],
  });
  // the engine refuses a file as a folder ("not a folder: ..."); then the file is imported
  const real = globalThis.fetch;
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (String(url).endsWith("/roots") && JSON.parse(String(init?.body)).path === "/d/one.csv")
      return { ok: false, status: 400, statusText: "Bad", json: async () => ({ detail: "not a folder: /d/one.csv" }) };
    if (String(url).endsWith("/sources/import")) return { ok: true, status: 200, statusText: "OK", headers: new Headers(), json: async () => created("/d/one.csv") };
    return real(url, init);
  }));
  render(<Home go={() => {}} />);
  await screen.findByRole("button", { name: "Choose a folder" });
  act(() => {
    window.dispatchEvent(new CustomEvent(DROPPED, { detail: ["/d/exports", "/d/one.csv"] }));
  });
  expect(await screen.findByText(/1 file found\./)).toBeInTheDocument();
  await waitFor(() => expect(globalThis.fetch).toHaveBeenCalledWith(expect.stringContaining("/sources/import"), expect.anything()));
});

test("in a plain browser there is a text field, and its button is never greyed out: with nothing typed it says what is missing", async () => {
  routes({ "GET /api/v1/overview": empty, "GET /api/v1/questions": [] });
  render(<Home go={() => {}} />);
  const add = await screen.findByRole("button", { name: "Add your files" });
  expect(add).toBeEnabled();
  expect(screen.queryByRole("button", { name: "Choose a folder" })).not.toBeInTheDocument();
  await userEvent.click(add);
  expect(screen.getByText("Type the place of a folder or a file first.")).toBeInTheDocument();
  expect(screen.getByLabelText("Folder or file on this computer")).toHaveFocus();
});

test("Data > Folders: choose a folder in the desktop app, or drop one on it", async () => {
  fakeDesktop("/d/exports");
  const roots: { id: number; path: string; name: string; last_scan: null; counts: object }[] = [];
  routes({
    "GET /api/v1/roots": () => roots,
    "GET /api/v1/sources": [],
    "POST /api/v1/roots": (_u: string, init?: RequestInit) => {
      const { path } = JSON.parse(String(init?.body));
      roots.push({ id: roots.length + 1, path, name: path.split("/").pop(), last_scan: null, counts: {} });
      return [file(1, `${path}/a.csv`), file(2, `${path}/x.json`, "skipped")];
    },
  });
  render(<FoldersView go={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: "Choose a folder" }));
  expect(await screen.findByRole("status")).toHaveTextContent("1 file found, 1 file left aside (see why below). Nothing is imported until you confirm.");
  act(() => {
    window.dispatchEvent(new CustomEvent(DROPPED, { detail: ["/d/more"] }));
  });
  expect(await screen.findByRole("region", { name: "/d/more" })).toBeInTheDocument();
});

const sheet = (member: string, table: string, outcome: string, rows: number | null, error: string | null = null) => ({ source_id: 20 + member.length, path: "/d/orders.xlsx", member, table, outcome, rows, error });

test("one workbook dropped on Welcome: each sheet, and a line that says how many are in, wait and are left aside", async () => {
  fakeDesktop();
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (String(url).endsWith("/roots")) return { ok: false, status: 400, statusText: "Bad", json: async () => ({ detail: "not a folder: /d/orders.xlsx" }) };
    if (String(url).endsWith("/sources/import"))
      return {
        ok: true, status: 200, statusText: "OK", headers: new Headers(),
        json: async () => [sheet("Orders", "orders.orders", "created", 3), sheet("Items", "orders.items", "created", 2), sheet("Refunds", "orders.refunds", "waiting", null, "an Excel error"), sheet("Old", "orders.old", "skipped", null, "the sheet is hidden in Excel")],
      };
    return { ok: true, status: 200, statusText: "OK", headers: new Headers(), json: async () => (String(url).endsWith("/overview") ? empty : []) };
  }));
  render(<Home go={() => {}} />);
  await screen.findByRole("button", { name: "Choose a folder" });
  act(() => {
    window.dispatchEvent(new CustomEvent(DROPPED, { detail: ["/d/orders.xlsx"] }));
  });
  const done = await screen.findByRole("region", { name: "What happened" });
  expect(done).toHaveTextContent("orders.xlsx: 2 sheets imported, 1 sheet waits for your answer, 1 sheet left aside");
  expect(done).toHaveTextContent(`orders.xlsx, sheet "Orders" imported as a new data set: 3 rows into orders`);
  expect(done).toHaveTextContent(`orders.xlsx, sheet "Old" left aside`);
  expect(done).toHaveTextContent("the sheet is hidden in Excel");
  expect(screen.getByRole("link", { name: "Answer its question" })).toBeInTheDocument();
});
