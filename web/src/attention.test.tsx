import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { App } from "./App";
import { attention } from "./attention";
import { FoldersView } from "./FoldersView";
import { Home } from "./Home";
import { bigExplore, routes } from "./test-utils";
import { Tree } from "./Tree";

afterEach(() => {
  vi.unstubAllGlobals();
  history.pushState(null, "", "/");
});

const problem = (kind: string, count: number, path = `/d/${kind}.json`) => ({ kind, title: `title ${kind}`, count, link: "/folders", items: [{ id: count + 100, path, member: "", table: "", why: `why ${kind}` }] });
const waitingFile = (id: number, name: string) => ({ id, root_id: 1, path: `/d/${name}`, format: "csv", target_table: "d.x", mode: "overwrite", status: "waiting", error: "q", rows: null, column_types: {} });
const overview = {
  counts: { namespaces: 1, tables: 3, rows: 10, size_bytes: 100, sources: 6 },
  recent_imports: [{ table: "d.orders", path: "/d/orders.csv", member: "", rows: 1417, at: "2026-12-03T10:00:00+00:00" }],
  recent_pushes: [],
  problems: [problem("error", 1), problem("skipped", 5), problem("dropped", 4)],
};

test("one count: waiting files plus what a person can act on; skipped files and removed data sets are not counted", () => {
  const a = attention(overview, [waitingFile(8, "b.csv"), waitingFile(9, "c.csv")] as never);
  expect(a.count).toBe(3);
  expect(a.problems.map((p) => p.kind)).toEqual(["error"]);
  const all = attention({ problems: ["error", "clash", "missing", "changed", "skipped", "dropped"].map((k) => problem(k, 1)) }, []);
  expect(all.problems.map((p) => p.kind)).toEqual(["error", "clash", "missing", "changed"]);
});

test("with only skipped files, Home and the sidebar say everything is fine", async () => {
  routes({ "GET /api/v1/overview": { ...overview, problems: [problem("skipped", 3)] }, "GET /api/v1/questions": [], "GET /api/v1/roots": [], "GET /api/v1/sources": [] });
  render(<App />);
  expect(await screen.findByText("Everything is fine")).toBeInTheDocument();
  const side = screen.getByRole("complementary");
  await waitFor(() => expect(within(side).getByText("All data up to date")).toBeInTheDocument());
  expect(screen.queryByText(/need attention|needs attention/)).not.toBeInTheDocument();
});

test("Home and the sidebar show the same number, and Home lists the waiting files first with a link to each question", async () => {
  routes({
    "GET /api/v1/overview": overview,
    "GET /api/v1/questions": [waitingFile(8, "orders_2026-10.csv"), waitingFile(9, "sales_2026-08.csv")],
    "GET /api/v1/roots": [],
    "GET /api/v1/sources": [],
  });
  render(<App />);
  const side = screen.getByRole("complementary");
  expect(await within(side).findByRole("button", { name: /3 files need attention/ })).toBeInTheDocument();
  const problems = await screen.findByLabelText("Problems to act on");
  expect(within(screen.getByRole("main")).getByRole("status")).toHaveTextContent("3 files need attention"); // Home's one line
  expect(within(problems).getByRole("heading")).toHaveTextContent("What to do");
  const items = within(problems).getAllByRole("listitem").map((li) => li.textContent ?? "");
  expect(items[0]).toMatch(/Files waiting for your answer/); // waiting first
  expect(problems).not.toHaveTextContent("title dropped");
  expect(problems).not.toHaveTextContent("title skipped");
  await userEvent.click(within(problems).getByRole("link", { name: "Answer the question about sales_2026-08.csv" }));
  expect(location.pathname + location.search).toBe("/data/question/9");
});

test("Home shows recent imports as a table", async () => {
  routes({ "GET /api/v1/overview": overview, "GET /api/v1/questions": [] });
  render(<Home go={() => {}} />);
  const imports = await screen.findByLabelText("Recent imports");
  expect(within(imports).getByRole("columnheader", { name: "Rows" })).toBeInTheDocument();
  expect(within(imports).getByRole("row", { name: /d\.orders 1,417/ })).toBeInTheDocument();
});

test("opening a data set opens its folder in the list and marks it", async () => {
  const data = bigExplore(3, 3);
  const { rerender } = render(<Tree data={data} selected={null} go={() => {}} />);
  expect(screen.queryByRole("link", { name: "t2" })).not.toBeInTheDocument();
  rerender(<Tree data={data} selected="db1.t2" go={() => {}} />);
  await waitFor(() => expect(screen.getByRole("button", { name: /^db1, / })).toHaveAttribute("aria-expanded", "true"));
  expect(screen.getByRole("link", { name: "t2" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("button", { name: /^db0, / })).toHaveAttribute("aria-expanded", "false");
});

test("a folder with nothing to import shows no Import button", async () => {
  routes({
    "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { imported: 1 } }],
    "GET /api/v1/sources": [{ id: 1, root_id: 1, path: "/d/a.csv", format: "csv", target_table: "d.a", mode: "overwrite", status: "imported", error: null, rows: 1, column_types: {} }],
  });
  render(<FoldersView go={() => {}} />);
  await screen.findByText("a.csv");
  expect(screen.queryByRole("button", { name: /^Import \d/ })).not.toBeInTheDocument();
});

test("a folder lists only its own files, not those of a folder whose name starts the same", async () => {
  const { inFolder } = await import("./FoldersView");
  const reports = { id: 1, path: "/d/reports" };
  expect(inFolder({ path: "/d/reports/a.csv", root_id: 1 }, reports)).toBe(true);
  expect(inFolder({ path: "/d/reports2/a.csv", root_id: 2 }, reports)).toBe(false);
  expect(inFolder({ path: "/d/reports2/a.csv" }, reports)).toBe(false); // without a folder number, by the path
  expect(inFolder({ path: "/d/reports/sub/a.csv" }, reports)).toBe(true);
  expect(inFolder({ path: "C:\\d\\reports\\a.csv" }, { id: 3, path: "C:\\d\\reports" })).toBe(true);
});

test("after a restore on another computer, Home says in one calm line that folders are not here, and nothing needs attention", async () => {
  routes({ "GET /api/v1/overview": { ...overview, problems: [], folders_not_here: 3 }, "GET /api/v1/questions": [], "GET /api/v1/roots": [], "GET /api/v1/sources": [] });
  render(<App />);
  expect(await screen.findByText("Everything is fine")).toBeInTheDocument();
  expect(screen.getByLabelText("Folders not on this computer")).toHaveTextContent("The files of 3 folders are not on this computer. Your data sets are complete.");
});
