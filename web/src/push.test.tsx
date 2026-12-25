import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { PushPanel } from "./PushPanel";
import { routes } from "./test-utils";

afterEach(() => vi.unstubAllGlobals());

const out = { state: "idle" } as const;
const signedIn = { signed_in: true, device_id: "dev_1", workspaces: [{ id: "ws_main", name: "Main" }], target_workspace_id: "ws_main", login: out };
const signedOut = { signed_in: false, reason: "not signed in: run `resink-catalog login` first", login: out };
const idle = { table: "shop.orders", current_snapshot_id: "5", targets: [], job: null };
const done = { state: "done", admission: null, error: null, lines: [], progress: { planned_snapshots: 1, snapshots: 1, files_uploaded: 2, bytes_uploaded: 2048, workspace_id: "ws_main", cloud_name: "orders", last_pushed_snapshot_id: "5" } };

test("signed out: the push button waits for a sign-in, and Sign in gives an ordinary link to the address the server gave", async () => {
  const open = vi.fn();
  vi.stubGlobal("open", open);
  let status: unknown = signedOut;
  const f = routes({
    "GET /api/v1/cloud": () => status,
    "GET /api/v1/tables/shop.orders/push": idle,
    "POST /api/v1/cloud/login": () => {
      status = { ...signedOut, login: { state: "waiting", url: "https://accounts.test/authorize?x=1" } };
      return { state: "waiting", url: "https://accounts.test/authorize?x=1" };
    },
  });
  render(<PushPanel name="shop.orders" blockers={[]} />);
  expect(await screen.findByText(/Not signed in/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Push this data set" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
  const link = await screen.findByRole("link", { name: "Open the sign-in page" });
  expect(link).toHaveAttribute("href", "https://accounts.test/authorize?x=1");
  expect(link).toHaveAttribute("target", "_blank");
  expect(link).toHaveAttribute("rel", "noopener");
  expect(open).not.toHaveBeenCalled(); // the desktop app opens ordinary links in the system browser; window.open is not used
  expect(f.mock.calls.some((c) => c[1]?.method === "POST" && String(c[0]).endsWith("/cloud/login"))).toBe(true);
});

test("a refused sign-in shows the reason", async () => {
  routes({
    "GET /api/v1/cloud": { ...signedOut, login: { state: "error", error: ["sign-in was not completed: access_denied"] } },
    "GET /api/v1/tables/shop.orders/push": idle,
  });
  render(<PushPanel name="shop.orders" blockers={[]} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("access_denied");
});

test("signed in: Push starts the job, shows progress and then the pushed state", async () => {
  let job: unknown = null;
  let targets: unknown[] = [];
  const f = routes({
    "GET /api/v1/cloud": signedIn,
    "GET /api/v1/tables/shop.orders/push": () => ({ ...idle, targets, job }),
    "POST /api/v1/tables/shop.orders/push": () => {
      job = done;
      targets = [{ workspace_id: "ws_main", target: "shop.orders", last_pushed_snapshot_id: "5", pushed_at: "2026-12-02T10:00:00+00:00", earlier: false, up_to_date: true }];
      return done;
    },
  });
  render(<PushPanel name="shop.orders" blockers={[]} />);
  expect(await screen.findByText(/pushes go to workspace/)).toHaveTextContent("Main");
  expect(screen.getByText("Never pushed.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Push this data set" }));
  expect(await screen.findByText("Up to date")).toBeInTheDocument();
  expect(screen.getByText(/Pushed 1 version: 2 files, 2.0 KB uploaded/)).toBeInTheDocument();
  expect(f.mock.calls.some((c) => c[1]?.method === "POST" && String(c[0]).endsWith("/tables/shop.orders/push"))).toBe(true);
});

test("a data set whose cloud copy is an earlier version says so", async () => {
  routes({
    "GET /api/v1/cloud": signedIn,
    "GET /api/v1/tables/shop.orders/push": { ...idle, targets: [{ workspace_id: "ws_main", target: "shop.orders", last_pushed_snapshot_id: "3", pushed_at: null, earlier: true, up_to_date: false }] },
  });
  render(<PushPanel name="shop.orders" blockers={[]} />);
  expect(await screen.findByText("Earlier version")).toBeInTheDocument();
});

test("over the included storage: the price is shown and nothing is sent until the user answers", async () => {
  let job: unknown = { state: "needs_confirmation", admission: { over_included_bytes: 5000, estimated_extra_monthly_cost: { amount: "0.02", currency: "USD" } }, error: null, lines: [], progress: null };
  const f = routes({
    "GET /api/v1/cloud": signedIn,
    "GET /api/v1/tables/shop.orders/push": () => ({ ...idle, job }),
    "POST /api/v1/tables/shop.orders/push/confirm": (_u: string, init?: RequestInit) => {
      job = JSON.parse(String(init?.body)).accept ? done : { ...done, state: "error", error: ["error: push declined"], progress: null };
      return job;
    },
  });
  render(<PushPanel name="shop.orders" blockers={[]} />);
  const dlg = await screen.findByRole("alertdialog", { name: "Confirm the price" });
  expect(dlg).toHaveTextContent("5,000 bytes");
  expect(dlg).toHaveTextContent("0.02 USD per month");
  expect(dlg).toHaveTextContent("Nothing has been sent yet");
  expect(screen.getByRole("button", { name: "Push this data set" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Cancel the push" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("push declined");
  const body = JSON.parse(String(f.mock.calls.find((c) => String(c[0]).endsWith("/confirm"))![1]!.body));
  expect(body).toEqual({ accept: false });
});

test("accepting the price continues the push", async () => {
  let job: unknown = { state: "needs_confirmation", admission: { over_included_bytes: 1, estimated_extra_monthly_cost: { amount: "1", currency: "EUR" } }, error: null, lines: [], progress: null };
  routes({
    "GET /api/v1/cloud": signedIn,
    "GET /api/v1/tables/shop.orders/push": () => ({ ...idle, job }),
    "POST /api/v1/tables/shop.orders/push/confirm": () => (job = done),
  });
  render(<PushPanel name="shop.orders" blockers={[]} />);
  await userEvent.click(await screen.findByRole("button", { name: "Continue and pay" }));
  await waitFor(() => expect(screen.getByText(/Pushed 1 version/)).toBeInTheDocument());
});

test("a failed push shows the cloud's reason, and sign out works", async () => {
  let status: unknown = signedIn;
  const f = routes({
    "GET /api/v1/cloud": () => status,
    "GET /api/v1/tables/shop.orders/push": { ...idle, job: { state: "error", admission: null, lines: [], progress: null, error: ["error: Workspace not allowed (forbidden)", "choose another workspace"] } },
    "POST /api/v1/cloud/logout": () => ((status = signedOut), { signed_out: true }),
  });
  render(<PushPanel name="shop.orders" blockers={[]} />);
  expect(await screen.findByText("error: Workspace not allowed (forbidden)")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
  expect(await screen.findByText(/Not signed in/)).toBeInTheDocument();
  expect(f.mock.calls.some((c) => String(c[0]).endsWith("/cloud/logout"))).toBe(true);
});

test("a data set the cloud cannot take says why and cannot be pushed", async () => {
  routes({ "GET /api/v1/cloud": signedIn, "GET /api/v1/tables/shop.orders/push": idle });
  render(<PushPanel name="shop.orders" blockers={["delete files"]} />);
  expect(await screen.findByRole("note")).toHaveTextContent("delete files");
  expect(screen.getByRole("button", { name: "Push this data set" })).toBeDisabled();
});
