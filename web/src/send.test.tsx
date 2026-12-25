import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SendPage } from "./SendPage";
import { routes } from "./test-utils";

afterEach(() => vi.unstubAllGlobals());

const at = new Date(2026, 11, 24, 10, 4).getTime();
const words = {
  first: "Check what will be sent. Nothing is sent before you press Send.",
  copy: "A copy goes to the cloud. Later changes are not sent unless you send again.",
  destination: "To: organisation North Tea, workspace Shop.",
  limits: "This uses 12 MB. Storage: 1.2 of 5 GB used. Sent today: 0 of 1 GB.",
  blocked: [] as string[],
  free: "Free during the preview.",
  preview: "This is a preview. It can be offline at times. Do not send confidential data.",
};
const item = (table: string, over = {}) => ({ table, target: table, cloud_name: table.replace(".", "__"), version_id: "5", version_ms: at, rows: 2500, size_bytes: 12_000_000, state: "send", reason: null, code: null, ...over });
const review = (items = [item("shop.orders")], over = {}) => ({ review_id: "r1", workspace_name: "Shop", organisation_name: "North Tea", items, uses_bytes: 12_000_000, words, can_send: true, ...over });
const tables = [{ name: "shop.orders", columns: [], snapshots: 1, rows: 2500, tags: [] }, { name: "shop.items", columns: [], snapshots: 1, rows: 40, tags: [] }];
const receipt = { table: "shop.orders", workspace_name: "Shop", organisation_name: "North Tea", cloud_table: "shop__orders", version_ms: at, version_id: "5", cloud_committed_at: "2026-12-25T10:05:00Z", cloud_snapshot_id: "1", rows: 2500, size_bytes: 12_000_000, query: "SELECT * FROM shop__orders LIMIT 100", query_page_url: "https://cloud.test/query" };
const job = (items: unknown[], summary: { kind: string; text: string }, over = {}) => ({ state: "done", cancelling: false, current: null, items, summary, destination: words.destination, ...over });
const body = (init?: RequestInit) => JSON.parse(String(init?.body ?? "{}"));

test("the review shows every part before Send, and nothing is sent until Send", async () => {
  const f = routes({ "GET /api/v1/tables": tables, "GET /api/v1/cloud/send": { job: null }, "POST /api/v1/cloud/review": review() });
  render(<SendPage search="?tables=shop.orders" go={vi.fn()} />);
  const card = await screen.findByRole("region", { name: "Review" });
  expect(card).toHaveTextContent(words.first);
  const row = within(card).getByRole("row", { name: /shop\.orders/ });
  expect(row).toHaveTextContent("version of 24 Dec 2026, 10:04");
  expect(row).toHaveTextContent("2,500");
  expect(row).toHaveTextContent("12 MB");
  expect(row).toHaveTextContent("shop__orders");
  for (const w of [words.copy, words.destination, words.limits, words.free]) expect(card).toHaveTextContent(w);
  expect(within(card).getByRole("button", { name: "Cancel" })).toBeEnabled();
  expect(within(card).getByRole("button", { name: "Send" })).toBeEnabled();
  expect(f.mock.calls.some((c) => String(c[0]).endsWith("/cloud/send") && c[1]?.method === "POST")).toBe(false);
  expect(body(f.mock.calls.find((c) => String(c[0]).endsWith("/cloud/review"))?.[1])).toEqual({ tables: ["shop.orders"], targets: {} });
});

test("what the review knows will be refused is shown there and Send is off", async () => {
  const blocked = "Not sent: this would go over today's sending limit (1 GB, 0.9 GB sent today). Try again after 26 Dec 2026, 01:00.";
  routes({ "GET /api/v1/tables": tables, "GET /api/v1/cloud/send": { job: null }, "POST /api/v1/cloud/review": review(undefined, { can_send: false, words: { ...words, blocked: [blocked] } }) });
  render(<SendPage search="?tables=shop.orders" go={vi.fn()} />);
  expect(await screen.findByRole("alert")).toHaveTextContent(blocked);
  expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
});

test("a name another data set uses: a question with a free name, and Send stays off until every name is free", async () => {
  const taken = "main.x already uses the name x in the cloud. Choose another name for default.x.";
  let n = 0;
  const f = routes({
    "GET /api/v1/tables": tables,
    "GET /api/v1/cloud/send": { job: null },
    "POST /api/v1/cloud/review": () =>
      n++ === 0
        ? review([item("main.x", { cloud_name: "x", size_bytes: 2300 }), item("default.x", { cloud_name: "x", size_bytes: 2300, state: "refused", reason: taken, code: "name_taken", suggest: "x_2" })], { can_send: false })
        : review([item("main.x", { cloud_name: "x" }), item("default.x", { cloud_name: "x_2", target: "x_2" })]),
  });
  render(<SendPage search="?tables=main.x,default.x" go={vi.fn()} />);
  const note = await screen.findByText(taken);
  expect(note).toHaveClass("warn-note");
  expect(note).not.toHaveTextContent("Not sent");
  expect(screen.getAllByRole("row", { name: /^default\.x/ })[0]).toHaveTextContent("2.3 KB"); // its size too
  expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  const field = screen.getByLabelText("Name in the cloud");
  expect(field).toHaveValue("x_2"); // a valid name in the cloud, not default.x_2
  await userEvent.clear(field);
  await userEvent.type(field, "x-2");
  expect(screen.getByRole("button", { name: "Use this name" })).toBeDisabled();
  await userEvent.clear(field);
  await userEvent.type(field, "x_2");
  await userEvent.click(screen.getByRole("button", { name: "Use this name" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled());
  const last = f.mock.calls.filter((c) => String(c[0]).endsWith("/cloud/review")).pop();
  expect(body(last?.[1])).toEqual({ tables: ["main.x", "default.x"], targets: { "default.x": "x_2" } });
});

test("the review ends with the preview sentence", async () => {
  routes({ "GET /api/v1/tables": tables, "GET /api/v1/cloud/send": { job: null }, "POST /api/v1/cloud/review": review() });
  render(<SendPage search="?tables=shop.orders" go={vi.fn()} />);
  expect(await screen.findByText(words.preview)).toBeInTheDocument();
  expect(screen.getByText(words.limits)).toBeInTheDocument();
});

test("cancelled is said once, in the neutral style, not as success", async () => {
  const cancelled = "Not sent. Nothing changed in the cloud.";
  const done = job([{ table: "shop.orders", state: "cancelled", reason: cancelled, too_late: false, sent_bytes: 100, total_bytes: 1000, receipt: null }], { kind: "cancelled", text: cancelled });
  routes({ "GET /api/v1/tables": tables, "GET /api/v1/cloud/send": { job: null }, "POST /api/v1/cloud/review": review(), "POST /api/v1/cloud/send": done });
  render(<SendPage search="?tables=shop.orders" go={vi.fn()} />);
  await userEvent.click(await screen.findByRole("button", { name: "Send" }));
  const said = await screen.findAllByText(cancelled);
  expect(said).toHaveLength(1);
  expect(said[0]).toHaveClass("plain-note");
  expect(document.querySelector(".notice, .badge.ok")).toBeNull();
});

test("while sending: progress with the bytes, and Cancel", async () => {
  const running = job([{ table: "shop.orders", state: "sending", reason: null, too_late: false, sent_bytes: 4_200_000, total_bytes: 12_000_000, receipt: null }, { table: "shop.items", state: "waiting", reason: null, too_late: false, sent_bytes: 0, total_bytes: 1000, receipt: null }], { kind: "running", text: "" }, { state: "running", current: "shop.orders" });
  let cancelled = false;
  routes({
    "GET /api/v1/tables": tables,
    "GET /api/v1/cloud/send": () => ({ job: cancelled ? { ...running, cancelling: true } : running }),
    "POST /api/v1/cloud/send/cancel": () => {
      cancelled = true;
      return { ...running, cancelling: true };
    },
  });
  render(<SendPage search="" go={vi.fn()} />);
  expect(await screen.findByText("Sending shop.orders: 4.2 MB of 12 MB")).toBeInTheDocument();
  expect(screen.getByText("Data set 1 of 2: shop.orders")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(await screen.findByText("Stopping…")).toBeInTheDocument();
});

test("cancelled: not sent and nothing changed in the cloud", async () => {
  const cancelled = "Not sent. Nothing changed in the cloud.";
  routes({ "GET /api/v1/tables": tables, "GET /api/v1/cloud/send": { job: job([{ table: "shop.orders", state: "cancelled", reason: cancelled, too_late: false, sent_bytes: 100, total_bytes: 1000, receipt: null }], { kind: "cancelled", text: cancelled }) } });
  render(<SendPage search="" go={vi.fn()} />);
  // a finished send is not resumed on opening the page: the page starts at the choice
  expect(await screen.findByRole("group", { name: "Data sets" })).toBeInTheDocument();
});

test("partly sent is a warning, never success, and lists every data set with its own result and receipt", async () => {
  const why = "Not sent: your role in this organisation may not send data. Ask an owner of the organisation for that right. Nothing changed in the cloud.";
  const finished = job(
    [
      { table: "shop.orders", state: "sent", reason: null, too_late: false, sent_bytes: 12_000_000, total_bytes: 12_000_000, receipt },
      { table: "shop.items", state: "not_sent", reason: why, too_late: false, sent_bytes: 0, total_bytes: 1000, receipt: null },
    ],
    { kind: "partly", text: "Partly sent: 1 of 2 data sets. Sent: shop.orders. Not sent: shop.items." },
  );
  const writeText = vi.fn(async () => undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  routes({ "GET /api/v1/tables": tables, "GET /api/v1/cloud/send": { job: null }, "POST /api/v1/cloud/review": review([item("shop.orders"), item("shop.items")]), "POST /api/v1/cloud/send": finished });
  render(<SendPage search="?tables=shop.orders,shop.items" go={vi.fn()} />);
  await userEvent.click(await screen.findByRole("button", { name: "Send" }));
  const result = await screen.findByRole("region", { name: "Result" });
  const badge = within(result).getByText("Partly sent: 1 of 2 data sets. Sent: shop.orders. Not sent: shop.items.");
  expect(badge).toHaveClass("warn");
  expect(result).toHaveTextContent(why);
  const rc = within(result).getByLabelText("Receipt for shop.orders");
  expect(rc).toHaveTextContent("Sent shop.orders to workspace Shop, organisation North Tea.");
  expect(rc).toHaveTextContent("Name in the cloudshop__orders");
  expect(rc).toHaveTextContent("Version here24 Dec 2026, 10:04");
  expect(rc).toHaveTextContent(/Saved in the cloud25 Dec 2026, \d\d:05/);
  expect(rc).toHaveTextContent("Rows: 2,500. Size: 12 MB.");
  expect(within(rc).getByLabelText("Query")).toHaveTextContent("SELECT * FROM shop__orders LIMIT 100");
  await userEvent.click(within(rc).getByRole("button", { name: "Copy" }));
  expect(writeText).toHaveBeenCalledWith("SELECT * FROM shop__orders LIMIT 100");
  expect(within(rc).getByRole("link", { name: "Open the query page" })).toHaveAttribute("href", "https://cloud.test/query");
  expect(within(rc).getByText("Details").closest("details")).not.toHaveAttribute("open"); // the ids are under Details
  expect(result).not.toHaveTextContent(/does not give|snapshot|push|credit|price/i);
});

test("a receipt leaves out what the service does not give", async () => {
  const bare = { ...receipt, organisation_name: null, cloud_committed_at: null, cloud_snapshot_id: null, size_bytes: null, query_page_url: null };
  routes({ "GET /api/v1/tables": tables, "GET /api/v1/cloud/send": { job: null }, "POST /api/v1/cloud/review": review(), "POST /api/v1/cloud/send": job([{ table: "shop.orders", state: "sent", reason: null, too_late: false, sent_bytes: 1, total_bytes: 1, receipt: bare }], { kind: "sent", text: "Sent." }) });
  render(<SendPage search="?tables=shop.orders" go={vi.fn()} />);
  await userEvent.click(await screen.findByRole("button", { name: "Send" }));
  const rc = await screen.findByLabelText("Receipt for shop.orders");
  expect(rc).toHaveTextContent("Sent shop.orders to workspace Shop.");
  expect(rc).not.toHaveTextContent(/Saved in the cloud|Size|query page|not known|organisation/i);
});

test("not known yet: Check again asks the service and then says Sent", async () => {
  const unknown = "We do not know yet whether the cloud saved shop.orders. Check again before you send.";
  routes({
    "GET /api/v1/tables": tables,
    "GET /api/v1/cloud/send": { job: null },
    "POST /api/v1/cloud/review": review(),
    "POST /api/v1/cloud/send": job([{ table: "shop.orders", state: "unknown", reason: unknown, too_late: false, sent_bytes: 1, total_bytes: 1, receipt: null }], { kind: "unknown", text: "Not known yet." }),
    "POST /api/v1/cloud/send/check": job([{ table: "shop.orders", state: "sent", reason: null, too_late: false, sent_bytes: 1, total_bytes: 1, receipt }], { kind: "sent", text: "Sent." }),
  });
  render(<SendPage search="?tables=shop.orders" go={vi.fn()} />);
  await userEvent.click(await screen.findByRole("button", { name: "Send" }));
  expect(await screen.findByText(unknown)).toBeInTheDocument();
  expect(screen.getByText("Not known yet.")).toHaveClass("warn");
  await userEvent.click(screen.getByRole("button", { name: "Check again" }));
  expect(await screen.findByLabelText("Receipt for shop.orders")).toBeInTheDocument();
  expect(screen.getByText("Sent.")).toHaveClass("ok");
});

test("too late to cancel is said only when the cloud had saved the version", async () => {
  routes({ "GET /api/v1/tables": tables, "GET /api/v1/cloud/send": { job: null }, "POST /api/v1/cloud/review": review(), "POST /api/v1/cloud/send": job([{ table: "shop.orders", state: "sent", reason: null, too_late: true, sent_bytes: 1, total_bytes: 1, receipt }], { kind: "sent", text: "Sent." }) });
  render(<SendPage search="?tables=shop.orders" go={vi.fn()} />);
  await userEvent.click(await screen.findByRole("button", { name: "Send" }));
  expect(await screen.findByText("Too late to cancel: the cloud had already saved this version.")).toBeInTheDocument();
});

test("a data set that misses a file's rows: the same amber Not complete line above Send, and Send stays on", async () => {
  const nc = { sentence: "Not complete: orders_2026-08.csv has changed since it was imported, so its rows are not in shop.orders.", files: [{ source_id: 4, file: "orders_2026-08.csv", table: "shop.orders", reason: "has changed since it was imported" }], more: 0 };
  const go = vi.fn();
  routes({ "GET /api/v1/tables": tables, "GET /api/v1/cloud/send": { job: null }, "POST /api/v1/cloud/review": review([item("shop.orders", { not_complete: nc })]) });
  render(<SendPage search="?tables=shop.orders" go={go} />);
  const line = await screen.findByRole("note", { name: "Not complete" });
  expect(line).toHaveTextContent(nc.sentence);
  expect(line).toHaveClass("warn-note");
  const send = screen.getByRole("button", { name: "Send" });
  expect(send).toBeEnabled();
  expect(line.compareDocumentPosition(send) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy(); // above Send
  await userEvent.click(within(line).getByRole("link", { name: "Open in Folders" }));
  expect(go).toHaveBeenCalledWith("/data/folders?source=4");
});

test("an unknown result is taken up again when the page opens, so Check again stays reachable", async () => {
  const unknown = "We do not know yet whether the cloud saved shop.orders. Check again before you send.";
  const waiting = job([{ table: "shop.orders", state: "unknown", reason: unknown, too_late: false, sent_bytes: 1, total_bytes: 1, receipt: null }], { kind: "unknown", text: "Not known yet." });
  const f = routes({ "GET /api/v1/tables": tables, "GET /api/v1/cloud/send": { job: waiting }, "POST /api/v1/cloud/review": review() });
  render(<SendPage search="" go={vi.fn()} />);
  expect(await screen.findByText(unknown)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Check again" })).toBeEnabled();
  await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).endsWith("/cloud/send"))).toBe(true));
});

test("a finished send whose results are all known is not taken up again: the page reviews", async () => {
  const sent = job([{ table: "shop.orders", state: "sent", reason: null, too_late: false, sent_bytes: 1, total_bytes: 1, receipt }], { kind: "sent", text: "Sent." });
  routes({ "GET /api/v1/tables": tables, "GET /api/v1/cloud/send": { job: sent }, "POST /api/v1/cloud/review": review() });
  render(<SendPage search="?tables=shop.orders" go={vi.fn()} />);
  expect(await screen.findByRole("region", { name: "Review" })).toBeInTheDocument();
});

test("quick clicks on the data sets: only the answer to the latest review is shown", async () => {
  const answers: ((v: unknown) => void)[] = [];
  routes({
    "GET /api/v1/tables": tables,
    "GET /api/v1/cloud/send": { job: null },
    "POST /api/v1/cloud/review": () => new Promise((resolve) => answers.push(resolve)),
  });
  render(<SendPage search="?tables=shop.orders" go={vi.fn()} />);
  await waitFor(() => expect(answers).toHaveLength(1));
  await userEvent.click(screen.getByRole("checkbox", { name: "shop.items" })); // ticked: orders and items
  await waitFor(() => expect(answers).toHaveLength(2));
  await userEvent.click(screen.getByRole("checkbox", { name: "shop.items" })); // unticked again: orders only
  await waitFor(() => expect(answers).toHaveLength(3));
  answers[2](review([item("shop.orders")], { review_id: "r3" }));
  expect(await screen.findByRole("region", { name: "Review" })).toBeInTheDocument();
  answers[0](review([item("shop.orders")], { review_id: "r1" }));
  answers[1](review([item("shop.orders"), item("shop.items")], { review_id: "r2" })); // older, with shop.items, late
  await new Promise((r) => setTimeout(r, 50));
  const card = screen.getByRole("region", { name: "Review" });
  expect(within(card).queryByRole("row", { name: /shop\.items/ })).toBeNull();
  expect(screen.queryByText("Checking with the cloud…")).toBeNull();
});
