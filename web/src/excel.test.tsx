import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { spreadsheetText, unreadSpreadsheets } from "./attention";
import { FoldersView } from "./FoldersView";
import { partName, partsWords, sourceName } from "./format";
import { Home } from "./Home";
import { QuestionPage } from "./QuestionPanel";
import { routes } from "./test-utils";

afterEach(() => vi.unstubAllGlobals());

const base = { root_id: 1, mode: "overwrite", rows: null, column_types: {}, content_hash: null, error: null };
const sheet = (id: number, member: string, status = "proposed", extra: object = {}) => ({
  ...base, id, path: "/d/sales_2026.xlsx", member, format: "xlsx", target_table: `sales_2026.${member.toLowerCase().replace(/\W+/g, "_")}`, status, ...extra,
});
const dateQuestion = {
  kind: "date_order", column: "Day", text: "Is 03/04/2026 the 3rd of April or the 4th of March?", examples: ["03/04/2026"],
  choices: [{ id: "dmy", label: "Day first" }, { id: "mdy", label: "Month first" }], recommended: null, why: "no date says which",
};
const book = [
  sheet(1, "Oct 2026"),
  sheet(2, "Sales/Q3"), // an Excel Table on a sheet with several
  sheet(3, "Cover", "skipped", { error: "no table: 4 cells of text, no rows of data" }),
  sheet(4, "Old prices", "skipped", { error: "hidden in Excel: to import it, unhide it in Excel (right-click a sheet tab > Unhide)" }),
  sheet(5, "Nov 2026", "waiting", { question: dateQuestion }),
  { ...base, id: 6, path: "/d/notes.csv", member: "", format: "csv", target_table: "d.notes", status: "proposed" },
];

test("a source is named by its file and, in a workbook, its sheet", () => {
  expect(sourceName("/d/sales_2026.xlsx", "Oct 2026")).toBe('sales_2026.xlsx, sheet "Oct 2026"');
  expect(sourceName("C:\\d\\book.XLSM", "Sales/Q3")).toBe('book.XLSM, sheet "Sales", table "Q3"');
  expect(sourceName("/d/shop.sqlite", "orders")).toBe('shop.sqlite, table "orders"');
  expect(sourceName("/d/a.csv", "")).toBe("a.csv");
  expect(partName("/d/a.csv", "")).toBe("");
  expect(partsWords(book.filter((s) => s.status === "proposed"))).toBe("1 file and 2 sheets");
  expect(partsWords([])).toBe("0 files");
});

test("Folders shows a workbook as one entry with its sheets under it; skipped sheets are listed with the reason", async () => {
  routes({
    "GET /api/v1/roots": [{ id: 1, path: "/d", name: "d", last_scan: null, counts: { proposed: 3, skipped: 2, waiting: 1 } }],
    "GET /api/v1/sources": book,
  });
  render(<FoldersView go={() => {}} />);
  const head = await screen.findByRole("rowheader", { name: /^sales_2026\.xlsx/ });
  expect(head).toHaveTextContent("sales_2026.xlsx workbook · 3 sheets, 2 not imported (see below)");
  const rows = screen.getAllByRole("row").map((r) => r.textContent ?? "");
  // the workbook's row, then its sheets in the workbook's order, then the CSV file
  expect(rows.findIndex((t) => t.startsWith("sales_2026.xlsx"))).toBe(1);
  expect(rows[2]).toMatch(/^Oct 2026/);
  expect(rows[3]).toMatch(/^Sales › Q3/);
  expect(rows[4]).toMatch(/^Nov 2026/);
  expect(rows[5]).toMatch(/^notes\.csv/);
  expect(screen.getByRole("group", { name: 'Question about sales_2026.xlsx, sheet "Nov 2026"' })).toBeInTheDocument();
  expect(screen.getByRole("note")).toHaveTextContent("1 sheet waits for your answer before importing; the others are not held up.");
  expect(screen.getByRole("button", { name: "Import 1 file and 2 sheets" })).toBeInTheDocument();
  const aside = screen.getByRole("list", { name: "Not imported from sales_2026.xlsx" });
  expect(within(aside).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
    "Sheet Cover: no table: 4 cells of text, no rows of data",
    "Sheet Old prices: hidden in Excel: to import it, unhide it in Excel (right-click a sheet tab > Unhide)",
  ]);
});

test("the question page and Home name the workbook and the sheet", async () => {
  routes({ "GET /api/v1/sources": book });
  render(<QuestionPage id={5} go={() => {}} />);
  expect(await screen.findByRole("heading", { name: 'A question about sales_2026.xlsx, sheet "Nov 2026"' })).toBeInTheDocument();
  expect(screen.getByRole("form", { name: 'Question about sales_2026.xlsx, sheet "Nov 2026"' })).toBeInTheDocument();
});

test("Home lists a waiting sheet by its workbook and sheet", async () => {
  const counts = { namespaces: 1, tables: 1, rows: 10, size_bytes: 100, sources: 6 };
  routes({ "GET /api/v1/overview": { counts, problems: [], recent_imports: [], recent_pushes: [] }, "GET /api/v1/questions": [book[4]] });
  render(<Home go={() => {}} />);
  const list = await screen.findByRole("list", { name: "Files waiting for your answer" });
  expect(list).toHaveTextContent('sales_2026.xlsx, sheet "Nov 2026" Answer the question');
  expect(within(list).getByRole("link", { name: 'Answer the question about sales_2026.xlsx, sheet "Nov 2026"' })).toBeInTheDocument();
});

test("Welcome names Excel first, and counts the sheets of a workbook it found", async () => {
  routes({
    "GET /api/v1/overview": { counts: { namespaces: 0, tables: 0, rows: 0, size_bytes: 0, sources: 0 }, problems: [], recent_imports: [], recent_pushes: [] },
    "GET /api/v1/questions": [],
    "POST /api/v1/roots": book,
  });
  render(<Home go={() => {}} />);
  expect(await screen.findByText(/^Bring in a folder of Excel, CSV, Parquet or SQLite files/)).toBeInTheDocument();
  await userEvent.type(screen.getByLabelText("Folder or file on this computer"), "/d{Enter}");
  const found = await screen.findByLabelText("Files found");
  expect(found).toHaveTextContent("1 file and 3 sheets found. 2 sheets left aside (not data).");
  expect(within(found).getByRole("button", { name: "Import 1 file and 3 sheets" })).toBeInTheDocument();
});

// ---------- spreadsheets the app cannot read: one calm line, never counted ----------

const unreadable = [
  { ...base, id: 21, path: "/d/old_orders.xls", member: "", format: "xls", target_table: "", status: "skipped", error: "an Excel 97-2003 workbook: open it in Excel and save it as an Excel Workbook (.xlsx)" },
  { ...base, id: 22, path: "/d/stock.ods", member: "", format: "ods", target_table: "", status: "skipped", error: "an OpenDocument spreadsheet: save it as an Excel Workbook (.xlsx), or each sheet as CSV" },
];
const info = [
  sheet(3, "Cover", "skipped", { error: "no table" }), // a sheet left aside in a workbook that was read: Folders only
  { ...base, id: 23, path: "/d/_expected.json", member: "", format: "json", target_table: "", status: "skipped", error: "JSON is not supported yet" },
];

test("only whole spreadsheets the app cannot read are named, and the fix only when it is saving as .xlsx", () => {
  expect(unreadSpreadsheets([...unreadable, ...info]).map((s) => s.id)).toEqual([21, 22]);
  expect(spreadsheetText(unreadable)).toBe("2 spreadsheets are not imported: save them as .xlsx.");
  expect(spreadsheetText([unreadable[0]])).toBe("1 spreadsheet is not imported: save it as .xlsx.");
  expect(spreadsheetText([{ path: "/d/a.numbers" }])).toBe("1 spreadsheet is not imported: save it as .xlsx.");
  expect(spreadsheetText([...unreadable, { path: "/d/locked.xlsx" }])).toBe("3 spreadsheets are not imported."); // a password: see why
  expect(spreadsheetText(unreadSpreadsheets(info))).toBeNull();
});

test("Everything is fine still says which spreadsheets are not imported, with a link to why, and counts nothing", async () => {
  const counts = { namespaces: 1, tables: 2, rows: 10, size_bytes: 100, sources: 6 };
  const skipped = { kind: "skipped", title: "Files and views that were skipped", count: 4, items: [], link: "/data/folders" };
  routes({
    "GET /api/v1/overview": { counts, problems: [skipped], recent_imports: [], recent_pushes: [] },
    "GET /api/v1/questions": [],
    "GET /api/v1/sources": [...book.slice(0, 2), ...unreadable, ...info],
  });
  const go = vi.fn();
  render(<Home go={go} />);
  expect(await screen.findByRole("status")).toHaveTextContent("Everything is fine");
  const line = await screen.findByLabelText("Spreadsheets not imported");
  expect(line).toHaveTextContent("2 spreadsheets are not imported: save them as .xlsx. See why in Folders");
  await userEvent.click(within(line).getByRole("link", { name: "See why in Folders" }));
  expect(go).toHaveBeenCalledWith("/data/folders?source=21"); // opens the reasons, the first one marked
});

test("with no unreadable spreadsheet there is no such line", async () => {
  const counts = { namespaces: 1, tables: 2, rows: 10, size_bytes: 100, sources: 3 };
  routes({ "GET /api/v1/overview": { counts, problems: [], recent_imports: [], recent_pushes: [] }, "GET /api/v1/questions": [], "GET /api/v1/sources": info });
  render(<Home go={() => {}} />);
  await screen.findByText("Everything is fine");
  expect(screen.queryByLabelText("Spreadsheets not imported")).not.toBeInTheDocument();
});

test("after adding a folder, Welcome and Folders say the same about unreadable spreadsheets", async () => {
  const found = [book[0], book[5], ...unreadable, info[1]];
  routes({
    "GET /api/v1/overview": { counts: { namespaces: 0, tables: 0, rows: 0, size_bytes: 0, sources: 0 }, problems: [], recent_imports: [], recent_pushes: [] },
    "GET /api/v1/questions": [],
    "POST /api/v1/roots": found,
  });
  render(<Home go={() => {}} />);
  await userEvent.type(await screen.findByLabelText("Folder or file on this computer"), "/d{Enter}");
  expect(await screen.findByLabelText("Files found")).toHaveTextContent(
    "1 file and 1 sheet found. 1 file left aside (not data). 2 spreadsheets are not imported: save them as .xlsx. Nothing is imported",
  );
});

test("Folders says it in its message after adding a folder", async () => {
  const roots: object[] = [];
  routes({
    "GET /api/v1/roots": () => roots,
    "GET /api/v1/sources": [],
    "POST /api/v1/roots": () => {
      roots.push({ id: 1, path: "/d", name: "d", last_scan: null, counts: {} });
      return [book[5], ...unreadable];
    },
  });
  render(<FoldersView go={() => {}} />);
  await userEvent.type(await screen.findByLabelText("Folder on this computer"), "/d{Enter}");
  expect(await screen.findByRole("status")).toHaveTextContent(
    "1 file found. 2 spreadsheets are not imported: save them as .xlsx. Nothing is imported until you confirm.",
  );
});
