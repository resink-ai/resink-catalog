import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Home } from "./Home";
import { rememberImport } from "./importNotes";
import { QuestionPage } from "./QuestionPanel";
import { TableDetail } from "./TablesView";
import { routes } from "./test-utils";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

const question = (recommended: string | null) => ({
  kind: "repeat", column: null, text: "2 orders of x.orders appear in more than one file. Which copy is right?",
  examples: ["order 17", "order 21"], choices: [{ id: "newest", label: "Keep the newest copy" }, { id: "keep", label: "Keep every copy" }],
  recommended, why: recommended ? "the newer file corrects the older one" : "the copies differ",
});
const waiting = (q: ReturnType<typeof question>) => ({ id: 7, root_id: 1, path: "/d/orders_2.csv", member: "", format: "csv", target_table: "x.orders", mode: "append", status: "waiting", error: null, rows: null, column_types: {}, question: q });

test("a question without a recommendation: nothing is chosen, the engine's reason is shown as given, and the answer says what happened", async () => {
  const answer = vi.fn((_u: string, init?: RequestInit) => {
    expect(JSON.parse(String(init?.body))).toEqual({ choice: "keep" });
    return [{ source_id: 7, path: "/d/orders_2.csv", table: "x.orders", outcome: "updated", rows: 40, error: null, notes: ["3 repeated orders left out"] }];
  });
  routes({ "GET /api/v1/sources": [waiting(question(null))], "POST /api/v1/sources/7/answer": answer });
  render(<QuestionPage id={7} go={() => {}} />);
  const form = await screen.findByRole("form", { name: "Question about orders_2.csv" });
  expect(within(form).getByText(question(null).text)).toBeInTheDocument();
  expect(within(form).getByText("order 17")).toBeInTheDocument(); // the examples from the file
  expect(within(form).getAllByRole("radio").filter((r) => (r as HTMLInputElement).checked)).toHaveLength(0);
  expect(within(form).queryByText(/\(recommended\)/)).not.toBeInTheDocument();
  expect(within(form).getByText("No choice is recommended: the copies differ.")).toBeInTheDocument();
  const use = within(form).getByRole("button", { name: "Use this answer" });
  expect(use).toBeDisabled();
  await userEvent.click(within(form).getByRole("radio", { name: /Keep every copy/ }));
  await userEvent.click(use);
  const happened = await screen.findByRole("region", { name: "What happened" });
  expect(happened).toHaveTextContent("40 rows");
  expect(happened).toHaveTextContent("3 repeated orders left out");
  expect(answer).toHaveBeenCalledTimes(1);
});

test("a recommended choice is chosen for you, with the engine's reason, and the panel works by keyboard", async () => {
  routes({ "GET /api/v1/sources": [waiting(question("newest"))] });
  render(<QuestionPage id={7} go={() => {}} />);
  const form = await screen.findByRole("form", { name: "Question about orders_2.csv" });
  expect(within(form).getByRole("radio", { name: /Keep the newest copy.*recommended/ })).toBeChecked();
  expect(within(form).getByText("Recommended because the newer file corrects the older one.")).toBeInTheDocument();
  within(form).getByRole("radio", { name: /newest/ }).focus();
  await userEvent.keyboard("{ArrowDown}");
  expect(within(form).getByRole("radio", { name: /Keep every copy/ })).toBeChecked();
  await userEvent.tab();
  expect(within(form).getByRole("button", { name: "Use this answer" })).toHaveFocus();
});

test("an import's note is shown on its data set, not only in Folders", async () => {
  rememberImport([{ source_id: 1, path: "/d/o.csv", table: "x.orders", outcome: "updated", rows: 5, error: null, notes: ["3 repeated orders left out"] }], "2026-12-20T10:00:00+00:00");
  routes({
    "GET /api/v1/tables/x.orders": { name: "x.orders", push_ready: true, tags: [], notes_total: 0, notes_next: null, notes: [], push_blockers: [], location: "x", schema: [], snapshots: [] },
    "GET /api/v1/tables/x.orders/sample": { columns: [], rows: [] },
  });
  render(<TableDetail name="x.orders" />);
  const note = await screen.findByRole("note", { name: "From the last import" });
  expect(note).toHaveTextContent("3 repeated orders left out");
});

test("an empty catalog welcomes with one action; a folder is looked at first and imported only on request", async () => {
  routes({
    "GET /api/v1/overview": { counts: { namespaces: 0, tables: 0, rows: 0, size_bytes: 0, sources: 0 }, problems: [], recent_imports: [], recent_pushes: [] },
    "GET /api/v1/questions": [],
    "POST /api/v1/roots": [
      { ...waiting(question(null)), status: "new", question: null },
      { ...waiting(question(null)), id: 8, path: "/d/readme.json", status: "skipped", question: null },
    ],
    "POST /api/v1/sources/import": [{ source_id: 7, path: "/d/orders_2.csv", table: "d.orders_2", outcome: "created", rows: 3, error: null }],
  });
  const go = vi.fn();
  render(<Home go={go} />);
  expect(await screen.findByRole("heading", { name: "Add your files" })).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Home" })).not.toBeInTheDocument();
  expect(screen.getByText(/Your files stay on this computer/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Try with sample orders" })).toBeInTheDocument(); // the second choice
  await userEvent.type(screen.getByLabelText("Folder or file on this computer"), "/d");
  await userEvent.click(screen.getByRole("button", { name: "Add your files" }));
  expect(await screen.findByText(/1 file found\. 1 file left aside \(not data\)/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Import 1 file" }));
  expect(await screen.findByRole("region", { name: "What happened" })).toHaveTextContent("3 rows");
  await userEvent.click(screen.getByRole("button", { name: "Open your data" }));
  expect(go).toHaveBeenCalledWith("/data");
});
