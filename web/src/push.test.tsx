import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { PushPanel } from "./PushPanel";
import { routes } from "./test-utils";

afterEach(() => vi.unstubAllGlobals());

const signedIn = { invited: true, signed_in: true, workspaces: [{ id: "w1", name: "Shop" }], target_workspace_id: "w1", login: { state: "idle" } };
const copy = { workspace_id: "w1", workspace_name: "Shop", target: "shop.orders", cloud_name: "shop__orders", last_pushed_snapshot_id: "5", version_ms: new Date(2026, 11, 24, 10, 4).getTime(), rows: 2500, pushed_at: null };
const state = (targets: unknown[] = [], sending = false) => ({ table: "shop.orders", current_snapshot_id: "5", targets, sending });

test("never sent: says so, and Send to cloud opens the review for this data set", async () => {
  routes({ "GET /api/v1/cloud": signedIn, "GET /api/v1/tables/shop.orders/push": state() });
  const go = vi.fn();
  render(<PushPanel name="shop.orders" blockers={[]} go={go} />);
  expect(await screen.findByText("Not in the cloud yet.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Send to cloud…" }));
  expect(go).toHaveBeenCalledWith("/send?tables=shop.orders");
});

test("sent and current: the version, rows, cloud name and workspace", async () => {
  routes({ "GET /api/v1/cloud": signedIn, "GET /api/v1/tables/shop.orders/push": state([{ ...copy, earlier: false, up_to_date: true }]) });
  const { container } = render(<PushPanel name="shop.orders" blockers={[]} />);
  expect(await screen.findByText(/In the cloud: the version of/)).toBeInTheDocument();
  expect(container).toHaveTextContent("In the cloud: the version of 24 Dec 2026, 10:04 (2,500 rows), as shop__orders in workspace Shop.");
});

test("changed since: the cloud keeps the earlier version until sent again", async () => {
  routes({ "GET /api/v1/cloud": signedIn, "GET /api/v1/tables/shop.orders/push": state([{ ...copy, earlier: true, up_to_date: false }]) });
  const { container } = render(<PushPanel name="shop.orders" blockers={[]} />);
  expect(await screen.findByText(/earlier version/)).toBeInTheDocument();
  expect(container).toHaveTextContent(
    "The cloud has an earlier version: the version of 24 Dec 2026, 10:04. This data set has changed since; the cloud keeps the earlier version until you send again.",
  );
});

test("not signed in: where to sign in, and no Send button", async () => {
  routes({ "GET /api/v1/cloud": { ...signedIn, signed_in: false }, "GET /api/v1/tables/shop.orders/push": state() });
  const { container } = render(<PushPanel name="shop.orders" blockers={[]} />);
  expect(await screen.findByRole("link", { name: "Sign in under Settings" })).toBeInTheDocument();
  expect(container).toHaveTextContent("Sign in under Settings to send this data set.");
  expect(screen.queryByRole("button", { name: "Send to cloud…" })).not.toBeInTheDocument();
});

test("a data set that cannot be sent says why, and Send is off", async () => {
  routes({ "GET /api/v1/cloud": signedIn, "GET /api/v1/tables/shop.orders/push": state() });
  render(<PushPanel name="shop.orders" blockers={["partitioned"]} />);
  expect(await screen.findByText("This data set cannot be sent yet: partitioned.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Send to cloud…" })).toBeDisabled();
});
