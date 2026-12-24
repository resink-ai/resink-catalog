import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ago, callWords, Connect } from "./Connect";
import { routes } from "./test-utils";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  localStorage.clear();
});

const entry = { command: "/Applications/Resink Catalog.app/Contents/Helpers/e/resink-catalog-engine", args: ["mcp", "--home", "/Users/a/.resink-catalog"] };
const status = (state: string, extra: object = {}) => ({
  state, config: "/Users/a/Library/Application Support/Claude/claude_desktop_config.json", claude_found: true,
  proposed: { "resink-catalog": entry }, current: null, problem: null, backup: null, ...extra,
});
const none = { latest: [], running: [], old_running: [] };

test("before connecting it says what Claude can see and what is added, and nothing is claimed", async () => {
  const post = vi.fn(() => status("connected"));
  routes({ "GET /api/v1/connect/claude": status("not_connected"), "GET /api/v1/ai/activity": none, "POST /api/v1/connect/claude": post });
  render(<Connect />);
  const card = await screen.findByRole("region", { name: "Claude desktop app" });
  expect(card).toHaveTextContent("When you ask Claude a question, it can read every data set here");
  expect(card).toHaveTextContent("Anthropic, the company behind Claude");
  expect(card).toHaveTextContent("It cannot import, change or delete your data, and your files are never changed.");
  expect(card).not.toHaveTextContent(/asks before/i);
  expect(within(card).queryByText("Connected")).not.toBeInTheDocument();
  expect(within(card).getByLabelText("The entry")).toHaveTextContent("resink-catalog-engine");
  await userEvent.click(within(card).getByRole("button", { name: "Connect Claude" }));
  expect(post).toHaveBeenCalledTimes(1);
  expect(await within(card).findByText("Waiting for Claude's first question.")).toBeInTheDocument(); // connected, but not yet proven
  expect(within(card).getByText("Connected")).toBeInTheDocument();
});

test("the proof comes from a real call: Claude read your list of data sets 5 seconds ago", async () => {
  const at = new Date(Date.now() - 5000).toISOString();
  routes({
    "GET /api/v1/connect/claude": status("connected"),
    "GET /api/v1/ai/activity": { latest: [{ at, client: "claude-ai", tool: "list_tables", tables: [], ok: true }], running: [], old_running: [] },
  });
  render(<Connect />);
  const proof = await screen.findByRole("region", { name: "Last seen" });
  expect(await within(proof).findByText(/read your list of data sets/)).toBeInTheDocument();
  expect(proof).toHaveTextContent(/Claude read your list of data sets (4|5|6) seconds ago\./);
});

test("a connection that Claude's file no longer has says so and offers to connect again", async () => {
  localStorage.setItem("rc-claude-connected", "1");
  routes({ "GET /api/v1/connect/claude": status("not_connected"), "GET /api/v1/ai/activity": none });
  render(<Connect />);
  expect(await screen.findByText("Not connected any more")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Connect Claude" })).toBeInTheDocument();
});

test("a moved program offers a repair; an entry that is not ours is replaced only on request; the disk image is refused", async () => {
  const post = vi.fn((_u: string, init?: RequestInit) => {
    expect(JSON.parse(String(init?.body))).toEqual({ replace: true });
    return status("connected");
  });
  routes({ "GET /api/v1/connect/claude": status("other", { current: { "resink-catalog": { command: "docker" } } }), "GET /api/v1/ai/activity": none, "POST /api/v1/connect/claude": post });
  const { unmount } = render(<Connect />);
  expect(await screen.findByLabelText("The connection there now")).toHaveTextContent("docker");
  await userEvent.click(screen.getByRole("button", { name: "Replace it" }));
  expect(post).toHaveBeenCalledTimes(1);
  unmount();

  routes({ "GET /api/v1/connect/claude": status("moved"), "GET /api/v1/ai/activity": none });
  const second = render(<Connect />);
  expect(await screen.findByRole("button", { name: "Repair the connection" })).toBeInTheDocument();
  second.unmount();

  routes({ "GET /api/v1/connect/claude": status("not_connected", { problem: "Move the app to Applications first, then connect again." }), "GET /api/v1/ai/activity": none });
  render(<Connect />);
  expect(await screen.findByText(/Move the app to Applications first/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Connect Claude" })).not.toBeInTheDocument();
});

test("disconnect, an older version still running, and the other tools' instructions", async () => {
  const del = vi.fn(() => status("not_connected"));
  routes({ "GET /api/v1/connect/claude": status("connected"), "GET /api/v1/ai/activity": { latest: [], running: [], old_running: [{ version: "0.0.1" }] }, "DELETE /api/v1/connect/claude": del });
  render(<Connect />);
  expect(await screen.findByText(/Claude still runs an older version/)).toBeInTheDocument();
  expect(screen.getByLabelText("Claude Code")).toHaveTextContent('claude mcp add resink-catalog -- "/Applications/Resink Catalog.app/Contents/Helpers/e/resink-catalog-engine" mcp --home /Users/a/.resink-catalog');
  expect(screen.getByLabelText("Cursor and other tools (MCP settings)")).toHaveTextContent('"mcpServers"');
  expect(screen.queryByText(/ChatGPT/)).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Disconnect" }));
  expect(del).toHaveBeenCalledTimes(1);
  expect(await screen.findByRole("button", { name: "Connect Claude" })).toBeInTheDocument();
  expect(screen.queryByText("Not connected any more")).not.toBeInTheDocument(); // disconnected on purpose
});

test("Claude's file is read again while the screen is open", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const get = vi.fn(() => status("connected"));
  routes({ "GET /api/v1/connect/claude": get, "GET /api/v1/ai/activity": none });
  render(<Connect />);
  await screen.findByText("Connected");
  await act(async () => {
    vi.advanceTimersByTime(5100);
  });
  expect(get.mock.calls.length).toBeGreaterThanOrEqual(2);
});

test("words for calls and times", () => {
  expect(callWords({ at: "", client: "", tool: "query_sql", tables: ["shop.orders"], ok: true })).toBe("ran a query on orders");
  expect(callWords({ at: "", client: "", tool: "write_note", tables: [], ok: true })).toBe("added a note to a data set");
  const now = Date.parse("2026-12-24T10:00:00Z");
  expect(ago("2026-12-24T09:59:55Z", now)).toBe("5 seconds ago");
  expect(ago("2026-12-24T09:57:00Z", now)).toBe("3 minutes ago");
});
