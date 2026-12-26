import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Settings } from "./Settings";
import { routes } from "./test-utils";

afterEach(() => {
  vi.unstubAllGlobals();
  delete window.resinkDesktop;
});

const aside = { name: ".restore-replaced-20261224T100000", replaced_at: "2026-12-24T10:00:00+00:00", size_bytes: 2048, data_sets: 4 };
const state = (over = {}) => ({ last: null, set_aside: [], home: "/Users/a/.resink-catalog", ...over });
const body = (init?: RequestInit) => JSON.parse(String(init?.body ?? "{}"));

test("Settings shows only what a person uses; the technical facts are under Advanced, closed", async () => {
  routes({ "GET /api/v1/info": { name: "resink-catalog", version: "0.9.0" }, "GET /api/v1/backup": state(), "GET /api/v1/cloud": { signed_in: false, login: { state: "idle" } } });
  render(<Settings theme="system" setTheme={() => {}} />);
  expect(await screen.findByRole("heading", { name: "Backup" })).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Cloud preview" })).not.toBeInTheDocument(); // no invitation: no cloud card
  const advanced = screen.getByText("Advanced").closest("details")!;
  expect(advanced).not.toHaveAttribute("open");
  await waitFor(() => expect(within(advanced).getByText("Resink Local Catalog 0.9.0")).toBeInTheDocument());
  expect(within(advanced).getByText("/Users/a/.resink-catalog")).toBeInTheDocument();
});

test("a backup says what it holds and what not, and where it can be restored, before it is made", async () => {
  const f = routes({ "GET /api/v1/backup": state(), "POST /api/v1/backup": { at: "2026-12-24T09:00:00+00:00", folder: "/b/Resink Catalog backup 2026-12-24 09.00.00", files: 12, size_bytes: 3 * 1024 * 1024 } });
  render(<Settings theme="system" setTheme={() => {}} />);
  const card = (await screen.findByRole("heading", { name: "Backup" })).closest("section")!;
  expect(card).toHaveTextContent("saved queries");
  expect(card).toHaveTextContent(/Not in a backup: your original files/);
  expect(within(card).getByRole("note")).toHaveTextContent("A backup can be restored on this or another computer, into any folder. Your original files are not part of it.");
  expect(card).toHaveTextContent("No backup made yet.");
  await userEvent.type(within(card).getByLabelText("Back up into the folder"), "/b");
  await userEvent.click(within(card).getByRole("button", { name: "Back up now…" }));
  expect(await within(card).findByText(/Backup made: 3.0 MB/)).toBeInTheDocument(); // in the Backup card, not Restore
  const restoreCard = screen.getByRole("heading", { name: "Restore" }).closest("section")!;
  expect(within(restoreCard).queryByText("Done")).not.toBeInTheDocument();
  expect(body(f.mock.calls.find((c) => c[1]?.method === "POST")?.[1])).toEqual({ path: "/b" });
});

test("Back up now into a folder that does not exist yet says so, and makes it only after the confirm", async () => {
  const posts: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const ok = (b: unknown) => ({ ok: true, status: 200, statusText: "OK", headers: new Headers(), json: async () => b });
      if (url.endsWith("/api/v1/backup") && init?.method === "POST") {
        const b = body(init);
        posts.push(b);
        if (!b.make) return { ok: false, status: 404, statusText: "Not Found", json: async () => ({ detail: "The folder /new/place does not exist yet." }) };
        return ok({ at: "2026-12-24T09:00:00+00:00", folder: "/new/place/Resink Catalog backup", files: 2, size_bytes: 2048 });
      }
      if (url.endsWith("/api/v1/backup")) return ok(state());
      return { ok: false, status: 404, statusText: "nf", json: async () => ({ detail: "no route" }) };
    }),
  );
  render(<Settings theme="system" setTheme={() => {}} />);
  const card = (await screen.findByRole("heading", { name: "Backup" })).closest("section")!;
  await userEvent.type(within(card).getByLabelText("Back up into the folder"), "/new/place");
  await userEvent.click(within(card).getByRole("button", { name: "Back up now…" }));
  const ask = await within(card).findByRole("alertdialog");
  expect(ask).toHaveTextContent("The folder /new/place does not exist yet. It will be made, and the backup put in it.");
  expect(posts).toEqual([{ path: "/new/place" }]); // nothing made yet
  await userEvent.click(within(ask).getByRole("button", { name: "Make it and back up" }));
  expect(await within(card).findByText(/Backup made: 2.0 KB/)).toBeInTheDocument();
  expect(posts).toEqual([{ path: "/new/place" }, { path: "/new/place", make: true }]);
});

test("a backup from another computer, without a cloud invitation: connect Claude again, and no cloud word", async () => {
  const check = { created_at: "2026-12-20T08:00:00+00:00", data_sets: 3, files: 9, size_bytes: 1024, elsewhere: true };
  routes({ "GET /api/v1/cloud": { invited: false, signed_in: false }, "GET /api/v1/backup": state(), "POST /api/v1/restore/check": check, "POST /api/v1/restore": { restored: check, moved_aside: null } });
  const { container } = render(<Settings theme="system" setTheme={() => {}} />);
  await userEvent.type(await screen.findByLabelText("Backup folder"), "/b/Resink Catalog backup 2026-12-20");
  await userEvent.click(screen.getByRole("button", { name: "Choose a backup…" }));
  await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Replace my data" }));
  const restoreCard = screen.getByRole("heading", { name: "Restore" }).closest("section")!;
  expect(await within(restoreCard).findByText(/Restored the state of/)).toHaveTextContent(
    "Connect Claude again on this computer: the connection is not part of a backup.",
  );
  container.querySelector("details.invitation")?.remove(); // "I have an invitation", closed: the one place allowed
  expect(container.textContent).not.toMatch(/cloud|invit|sign in|push|send/i);
});

test("a backup from another computer, with a cloud invitation, says to sign in and connect Claude again", async () => {
  const check = { created_at: "2026-12-20T08:00:00+00:00", data_sets: 3, files: 9, size_bytes: 1024, elsewhere: true };
  routes({ "GET /api/v1/cloud": { invited: true, invitation: "https://cloud.test", signed_in: false, login: { state: "idle" } }, "GET /api/v1/backup": state(), "POST /api/v1/restore/check": check, "POST /api/v1/restore": { restored: check, moved_aside: null } });
  render(<Settings theme="system" setTheme={() => {}} />);
  await userEvent.type(await screen.findByLabelText("Backup folder"), "/b/Resink Catalog backup 2026-12-20");
  await userEvent.click(screen.getByRole("button", { name: "Choose a backup…" }));
  await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Replace my data" }));
  const restoreCard = screen.getByRole("heading", { name: "Restore" }).closest("section")!;
  expect(await within(restoreCard).findByText(/Restored the state of/)).toHaveTextContent(
    "Sign in to the cloud and connect Claude again on this computer: they are not part of a backup.",
  );
});

test("in the desktop app the folder is chosen in the system's window", async () => {
  window.resinkDesktop = { pickPath: vi.fn(async () => "/chosen") };
  const f = routes({ "GET /api/v1/backup": state(), "POST /api/v1/backup": { at: "2026-12-24T09:00:00+00:00", folder: "/chosen/x", files: 1, size_bytes: 10 } });
  render(<Settings theme="system" setTheme={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: "Back up now…" }));
  expect(window.resinkDesktop.pickPath).toHaveBeenCalledWith("folder");
  await screen.findByText(/Backup made/);
  expect(body(f.mock.calls.find((c) => c[1]?.method === "POST")?.[1])).toEqual({ path: "/chosen" });
});

test("restore checks first, warns what is replaced, and runs only after the confirm", async () => {
  let restored = false;
  const f = routes({
    "GET /api/v1/backup": () => state(restored ? { set_aside: [aside] } : {}),
    "POST /api/v1/restore/check": { created_at: "2026-12-20T08:00:00+00:00", data_sets: 3, files: 9, size_bytes: 1024 },
    "POST /api/v1/restore": () => ((restored = true), { restored: { created_at: "2026-12-20T08:00:00+00:00", data_sets: 3, files: 9, size_bytes: 1024 }, moved_aside: aside }),
  });
  render(<Settings theme="system" setTheme={() => {}} />);
  await userEvent.type(await screen.findByLabelText("Backup folder"), "/b/Resink Catalog backup 2026-12-20");
  await userEvent.click(screen.getByRole("button", { name: "Choose a backup…" }));
  const dialog = await screen.findByRole("alertdialog");
  expect(dialog).toHaveTextContent("3 data sets");
  expect(dialog).toHaveTextContent(/replaces all your data sets, notes, saved queries/);
  expect(dialog).toHaveTextContent(/kept under Earlier states/);
  expect(dialog).toHaveTextContent(/original files are not touched/);
  expect(f.mock.calls.some((c) => String(c[0]) === "/api/v1/restore")).toBe(false); // nothing yet
  await userEvent.click(within(dialog).getByRole("button", { name: "Replace my data" }));
  expect(await screen.findByText(/Restored the state of/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Show the restored data" })).toBeInTheDocument();
  expect(await screen.findByRole("heading", { name: "Earlier states" })).toBeInTheDocument();
});

test("a refused restore says why, in the engine's words", async () => {
  vi.stubGlobal("fetch", vi.fn(async (url: string) =>
    String(url).endsWith("/check")
      ? { ok: false, status: 409, statusText: "Conflict", json: async () => ({ detail: "This backup was made for a data folder in another place." }) }
      : { ok: true, status: 200, statusText: "OK", json: async () => state() }));
  render(<Settings theme="system" setTheme={() => {}} />);
  await userEvent.type(await screen.findByLabelText("Backup folder"), "/x");
  await userEvent.click(screen.getByRole("button", { name: "Choose a backup…" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("another place");
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
});

test("an earlier state shows its date and size, can be gone back to, and is deleted only after a second click", async () => {
  let list = [aside];
  const f = routes({
    "GET /api/v1/backup": () => state({ set_aside: list }),
    [`POST /api/v1/restore/set-aside/${encodeURIComponent(aside.name)}`]: { restored: { created_at: aside.replaced_at, data_sets: 4, files: 1, size_bytes: 2048 }, moved_aside: null },
    [`DELETE /api/v1/restore/set-aside/${encodeURIComponent(aside.name)}`]: () => ((list = []), { set_aside: [] }),
  });
  render(<Settings theme="system" setTheme={() => {}} />);
  const earlier = (await screen.findByRole("heading", { name: "Earlier states" })).closest("section")!;
  expect(earlier).toHaveTextContent("4 data sets, 2.0 KB");
  await userEvent.click(within(earlier).getByRole("button", { name: "Go back to this" }));
  const dialog = await screen.findByRole("alertdialog");
  await userEvent.click(within(dialog).getByRole("button", { name: "Replace my data" }));
  expect(await screen.findByText(/Restored the state of/)).toBeInTheDocument();
  await userEvent.click(within(earlier).getByRole("button", { name: /^Delete the state replaced/ }));
  expect(f.mock.calls.some((c) => c[1]?.method === "DELETE")).toBe(false);
  expect(earlier).toHaveTextContent("cannot be undone");
  await userEvent.click(within(earlier).getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(screen.queryByRole("heading", { name: "Earlier states" })).not.toBeInTheDocument());
});
