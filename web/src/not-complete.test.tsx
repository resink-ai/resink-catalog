import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SqlView } from "./SqlView";
import { TableDetail } from "./TablesView";
import { routes } from "./test-utils";

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

const WAITS = "Not complete: bank_statement_2026-11.csv waits for your answer, so its rows are not in bank.bank_statement.";
const notComplete = {
  sentence: WAITS,
  files: [{ source_id: 7, file: "bank_statement_2026-11.csv", table: "bank.bank_statement", reason: "waits for your answer" }],
  more: 0,
};
const explore = {
  namespaces: [{ name: "bank", tables: [{ name: "bank.bank_statement", table: "bank_statement", rows: 26, columns: [{ name: "Amount", type: "decimal(18, 2)" }], tags: [], notes: [] }] }],
};
const info = {
  name: "bank.bank_statement",
  push_ready: true,
  tags: [],
  notes_total: 0,
  notes_next: null,
  notes: [],
  push_blockers: [],
  location: "x",
  schema: [{ name: "Amount", type: "decimal(18, 2)", required: false }],
  snapshots: [{ snapshot_id: 1, timestamp_ms: 1700000000000, operation: "append", added_records: 26, deleted_records: 0, total_records: 26 }],
};

test("a query result says above it which file is missing, with a way to its question", async () => {
  routes({
    "GET /api/v1/explore": explore,
    "POST /api/v1/query": { columns: ["total"], types: ["decimal(38, 2)"], rows: [["8458.01"]], truncated: false, not_complete: notComplete },
  });
  const go = vi.fn();
  render(<SqlView go={go} />);
  await userEvent.type(await screen.findByLabelText("SQL query"), 'select sum("Amount") from bank.bank_statement');
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  const line = await screen.findByRole("note", { name: "Not complete" });
  expect(line).toHaveTextContent(WAITS);
  expect(line.compareDocumentPosition(screen.getByRole("table", { name: "Query result" })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  await userEvent.click(screen.getByRole("link", { name: "Answer the question" }));
  expect(go).toHaveBeenCalledWith("/data/folders?source=7");
});

test("a complete result shows no line", async () => {
  routes({ "GET /api/v1/explore": explore, "POST /api/v1/query": { columns: ["n"], rows: [[26]], truncated: false } });
  render(<SqlView />);
  await userEvent.type(await screen.findByLabelText("SQL query"), "select count(*) from bank.bank_statement");
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByRole("cell", { name: "26" });
  expect(screen.queryByRole("note", { name: "Not complete" })).toBeNull();
});

test("the data set's page shows the same line above its rows and its profile, not above its columns", async () => {
  routes({
    "GET /api/v1/tables/bank.bank_statement": { ...info, not_complete: { ...notComplete, files: [{ ...notComplete.files[0], reason: "could not be imported" }] } },
    "GET /api/v1/tables/bank.bank_statement/sample": { columns: ["Amount"], rows: [["1.00"]] },
  });
  render(<TableDetail name="bank.bank_statement" go={() => {}} />);
  expect(await screen.findByRole("note", { name: "Not complete" })).toHaveTextContent(WAITS);
  expect(screen.getByRole("link", { name: "Open in Folders" })).toBeInTheDocument(); // not a question: its row in Folders
  await userEvent.click(screen.getByRole("tab", { name: "Columns" }));
  expect(screen.queryByRole("note", { name: "Not complete" })).toBeNull();
  await userEvent.click(screen.getByRole("tab", { name: "Data profile" }));
  expect(screen.getByRole("note", { name: "Not complete" })).toBeInTheDocument();
});
