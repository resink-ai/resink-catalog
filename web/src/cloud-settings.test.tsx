import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Settings } from "./Settings";
import { routes } from "./test-utils";

afterEach(() => vi.unstubAllGlobals());

const idle = { state: "idle" } as const;
const invited = { invited: true, invitation: "https://cloud.test", signed_in: false, login: idle };
const signedIn = { ...invited, signed_in: true, device_id: "dev_1", workspaces: [{ id: "w1", name: "Shop" }], target_workspace_id: "w1", organisation_name: "North Tea" };
const base = { "GET /api/v1/info": { name: "resink-catalog", version: "0.9.0" }, "GET /api/v1/backup": { last: null, set_aside: [], home: "/h" } };

test("without an invitation the only cloud words in Settings are a closed 'I have an invitation'", async () => {
  routes({ ...base, "GET /api/v1/cloud": { invited: false, signed_in: false } });
  const { container } = render(<Settings theme="system" setTheme={() => {}} />);
  const summary = await screen.findByText("I have an invitation");
  expect(summary.closest("details")).not.toHaveAttribute("open");
  await waitFor(() => expect(within(screen.getByText("Advanced").closest("details")!).getByText("Resink Local Catalog 0.9.0")).toBeInTheDocument());
  summary.closest("details")!.remove(); // closed: its field and button show only once it is opened
  const text = container.textContent ?? "";
  expect(text).not.toMatch(/cloud|invit|sign in|push|send/i);
});

test("an invited address that is not https is refused with the reason; an https one shows the invitation", async () => {
  let status: unknown = { invited: false, signed_in: false };
  const f = routes({ ...base, "GET /api/v1/cloud": () => status });
  const ok = f.getMockImplementation()!;
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "POST" && url.endsWith("/cloud/invitation")) {
      const { url: given } = JSON.parse(String(init.body));
      if (!given.startsWith("https://")) return { ok: false, status: 400, statusText: "Bad", json: async () => ({ detail: "Use the https address from your invitation." }) };
      status = invited;
      return { ok: true, status: 200, statusText: "OK", json: async () => invited };
    }
    return ok(url, init);
  }));
  render(<Settings theme="system" setTheme={() => {}} />);
  await userEvent.click(await screen.findByText("I have an invitation"));
  const field = screen.getByLabelText("Invited address");
  expect(field).toHaveAttribute("placeholder", "https://…");
  await userEvent.type(field, "http://cloud.test");
  await userEvent.click(screen.getByRole("button", { name: "Connect" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Use the https address from your invitation.");
  await userEvent.clear(field);
  await userEvent.type(field, "https://cloud.test");
  await userEvent.click(screen.getByRole("button", { name: "Connect" }));
  const card = (await screen.findByRole("heading", { name: "Cloud preview" })).closest("section")!;
  expect(card).toHaveTextContent("Invitation for https://cloud.test. Sign in to send data sets to your organisation's workspace.");
  expect(within(card).getByRole("button", { name: "Sign in" })).toBeInTheDocument();
  expect(within(card).getByRole("button", { name: "Remove invitation" })).toBeInTheDocument();
});

const about = { organisation_name: "North Tea", workspace_name: "Shop" };

test("signed in: organisation, workspace, and that what was sent stays in the cloud", async () => {
  routes({ ...base, "GET /api/v1/cloud": signedIn, "GET /api/v1/cloud/about": about });
  render(<Settings theme="system" setTheme={() => {}} />);
  const card = (await screen.findByRole("heading", { name: "Cloud preview" })).closest("section")!;
  await waitFor(() => expect(card).toHaveTextContent("Signed in. Organisation: North Tea. Workspace: Shop."));
  expect(card).toHaveTextContent("This is a preview. It can be offline at times. Do not send confidential data.");
  expect(card).toHaveTextContent("What you sent stays in the cloud. To have it deleted, write to contact@resink.ai. Deleting a data set here does not delete it in the cloud.");
  expect(within(card).getByRole("link", { name: "contact@resink.ai" })).toHaveAttribute("href", "mailto:contact@resink.ai");
  expect(within(card).getByRole("button", { name: "Sign out" })).toBeInTheDocument();
  expect(within(card).queryByRole("button", { name: "Remove invitation" })).not.toBeInTheDocument();
});

test("when the organisation's name cannot be read, the word is left out, never 'not known'", async () => {
  routes({ ...base, "GET /api/v1/cloud": signedIn, "GET /api/v1/cloud/about": { organisation_name: null, workspace_name: null } });
  render(<Settings theme="system" setTheme={() => {}} />);
  const card = (await screen.findByRole("heading", { name: "Cloud preview" })).closest("section")!;
  await waitFor(() => expect(card).toHaveTextContent("Signed in. Workspace: Shop."));
  expect(card).not.toHaveTextContent(/Organisation|not known/);
});

test("a sign-in that did not finish says so", async () => {
  routes({ ...base, "GET /api/v1/cloud": { ...invited, login: { state: "error", error: ["sign-in was not completed: access_denied"] } } });
  render(<Settings theme="system" setTheme={() => {}} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Sign-in did not finish: sign-in was not completed: access_denied. Try again.");
});
