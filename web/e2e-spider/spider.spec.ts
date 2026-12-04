import { mkdirSync, readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";

// One run through the whole UI on a catalog made from the Spider2 SQLite import (412 tables, 30 namespaces), plus the
// local fake cloud. Screenshots go to SHOTS (desktop and narrow).
// Screenshots go to $SHOTS, or to web/e2e-shots (inside the repo, git-ignored).
const SHOTS = process.env.SHOTS ?? "e2e-shots";
mkdirSync(SHOTS, { recursive: true });
const NAMESPACES = 32; // 30 databases, e2e (versions) and lng (the long-path files)
const TABLES = 415; // 412 tables, e2e.versions, lng.trk and lng.changed
const LINK = "/#token=e2e-token";
const shot = (page: Page, name: string) => page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: false });
const editor = (page: Page) => page.getByRole("textbox", { name: "SQL query" });
const nav = (page: Page) => page.getByRole("navigation", { name: "Main" });

async function setSql(page: Page, sql: string) {
  await editor(page).click();
  await page.keyboard.press("Control+A");
  await page.keyboard.press("Delete");
  await page.keyboard.type(sql);
  await page.keyboard.press("Escape"); // close a completion popup the typing opened
}

test.describe.configure({ mode: "serial" });

let page: Page;
test.beforeAll(async ({ browser }) => {
  page = await (await browser.newContext({ viewport: { width: 1280, height: 860 }, acceptDownloads: true })).newPage();
  await page.goto(LINK);
});
test.afterAll(async () => page.context().close());

test("home: counts for the whole Spider2 catalog and the problems to act on", async () => {
  await expect(page.getByRole("heading", { name: "Home" })).toBeVisible();
  const counts = page.getByLabel("Counts");
  await expect(counts).toContainText(String(NAMESPACES));
  await expect(counts).toContainText(String(TABLES));
  const problems = page.getByLabel("Problems to act on");
  await expect(problems).toContainText("Files and views that were skipped"); // the 28 SQLite views
  await shot(page, "01-home-desktop");
});

test("tables: find a table by a column in the tree of 415 tables, and open it", async () => {
  await nav(page).getByRole("link", { name: "Tables" }).click();
  const tree = page.getByRole("tree", { name: "Namespaces" });
  await expect(tree.getByRole("treeitem", { expanded: false }).first()).toBeVisible();
  expect(await tree.getByRole("treeitem", { expanded: false }).count()).toBeGreaterThanOrEqual(NAMESPACES); // collapsed namespaces, not 415 tables
  await shot(page, "02-tree-desktop");
  await page.getByLabel("Search tables, columns, tags and notes").fill("Milliseconds");
  await expect(page.getByRole("status").filter({ hasText: "tables match" })).toContainText(new RegExp(`\\d+ of ${TABLES} tables match`));
  await expect(page.getByRole("link", { name: "tracks", exact: true }).first()).toBeVisible();
  await expect(page.getByText("matches column Milliseconds").first()).toBeVisible();
  await shot(page, "03-search-desktop");
  await page.getByLabel("Search tables, columns, tags and notes").fill("chinook tracks");
  await page.getByRole("link", { name: "tracks", exact: true }).click();
  await expect(page.getByRole("heading", { name: /chinook\.tracks/ })).toBeVisible();
});

test("browsing without a search: every namespace expanded shows every table, in the tree and in the SQL schema browser", async () => {
  await page.goto("/tables");
  const tree = page.getByRole("tree", { name: "Namespaces" });
  const buttons = tree.locator("button.tree-ns");
  await expect(buttons).toHaveCount(NAMESPACES);
  for (let i = 0; i < NAMESPACES; i++) await buttons.nth(i).click();
  await expect(tree.locator("a")).toHaveCount(TABLES); // none dropped
  await expect(tree.locator("button.tree-ns[aria-expanded=true]")).toHaveCount(NAMESPACES);
  await shot(page, "02b-tree-all-expanded-desktop");
  await page.goto("/sql");
  const schema = page.getByLabel("Schema browser");
  const sb = schema.locator("button.tree-ns");
  await expect(sb).toHaveCount(NAMESPACES);
  for (let i = 0; i < NAMESPACES; i++) await sb.nth(i).click();
  await expect(schema.getByRole("button", { name: /^Insert / }).filter({ hasNotText: /^$/ })).toHaveCount(TABLES);
  await page.goto("/tables/chinook.tracks"); // the next tests continue on this table's page
});

test("details tab: size, files, location and the source file", async () => {
  await page.getByRole("tab", { name: "Details" }).click();
  const d = page.getByLabel("Details");
  await expect(d).toContainText("Size on disk");
  await expect(d).toContainText("Data files");
  await expect(d).toContainText("Iceberg v2, PARQUET");
  await expect(page.getByLabel("Source files")).toContainText("chinook.sqlite");
  await shot(page, "04-details-desktop");
});

test("data profile: on demand, per column", async () => {
  await page.getByRole("tab", { name: "Data profile" }).click();
  await page.getByRole("button", { name: "Profile this table" }).click();
  const prof = page.getByRole("table", { name: "Column profile" });
  await expect(prof).toBeVisible();
  await expect(prof.getByRole("row", { name: /^Milliseconds/ })).toBeVisible();
  await expect(prof.getByRole("row", { name: /^Name/ })).toContainText("("); // top values for a text column
  await shot(page, "05-profile-desktop");
});

test("query this table from its page; autocomplete; run the selected text; charts", async () => {
  await page.getByRole("button", { name: "Query this table" }).click();
  await expect(page).toHaveURL(/\/sql$/); // the link is taken out of the address bar once it has been used
  const tabs = await page.getByRole("tab").count();
  await page.reload(); // L1: a reload does not open the link's tab again
  await expect(editor(page)).toContainText("select * from tracks limit 100");
  expect(await page.getByRole("tab").count()).toBe(tabs);
  await page.goto("/sql?table=chinook.tracks"); // the same link once more: back to its tab, not a new one
  await expect(editor(page)).toContainText("select * from tracks limit 100");
  expect(await page.getByRole("tab").count()).toBe(tabs);
  await expect(editor(page)).toContainText("select * from tracks limit 100");
  await expect(page.getByLabel("Default namespace")).toHaveValue("chinook");
  await page.getByRole("button", { name: "Run" }).click();
  await expect(page.getByRole("cell", { name: "TrackId" }).or(page.getByRole("columnheader", { name: "TrackId" }))).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "rows" })).toContainText("100 rows");
  await shot(page, "06-sql-desktop");

  // autocomplete: namespaces, then tables, then columns
  await setSql(page, "select * from chinoo");
  await page.keyboard.press("Control+Space");
  const popup = page.locator(".cm-tooltip-autocomplete");
  await expect(popup).toBeVisible();
  await expect(popup).toContainText("chinook");
  await shot(page, "07-autocomplete-desktop");
  await page.keyboard.press("Escape");
  await setSql(page, "select * from chinook.genr");
  await page.keyboard.press("Control+Space");
  await expect(page.locator(".cm-tooltip-autocomplete")).toContainText("genres");
  await page.waitForTimeout(300); // CodeMirror ignores a key for the first moments after a popup opens
  await page.keyboard.press("Enter");
  await expect(editor(page)).toContainText("chinook.genres");
  await setSql(page, "select Milli from tracks"); // a bare column name: the columns of the table after FROM
  for (let i = 0; i < " from tracks".length; i++) await page.keyboard.press("ArrowLeft");
  await page.keyboard.press("Control+Space");
  await expect(page.locator(".cm-tooltip-autocomplete")).toContainText("Milliseconds");
  await page.keyboard.press("Escape");

  // highlighting: keywords get their own style
  await expect(page.locator(".cm-content .tok-keyword, .cm-content [class*='ͼ']").first()).toBeVisible();

  // run only the selected text
  await setSql(page, "select 1 as whole_query");
  await page.keyboard.type(" --");
  await page.keyboard.press("Home");
  await page.keyboard.press("Shift+End");
  await page.keyboard.press("Shift+Home"); // everything selected
  await page.keyboard.press("Home");
  await page.keyboard.down("Shift");
  for (let i = 0; i < "select 1 as whole_query".length; i++) await page.keyboard.press("ArrowRight");
  await page.keyboard.up("Shift");
  await page.keyboard.press("Control+Enter");
  await expect(page.getByRole("columnheader", { name: "whole_query" })).toBeVisible();

  // chart a result
  await setSql(page, "select GenreId, count(*) as n from tracks group by 1 order by 1");
  await page.getByRole("button", { name: "Run" }).click();
  await expect(page.getByRole("columnheader", { name: "GenreId" })).toBeVisible();
  await page.getByRole("button", { name: "Chart this result" }).click();
  const chart = page.getByRole("img", { name: /bar chart of n by GenreId/ });
  await expect(chart).toBeVisible();
  expect(await chart.locator("rect[data-point]").count()).toBeGreaterThan(10);
  await shot(page, "08-chart-desktop");
  await page.getByLabel("Chart type").selectOption("line");
  await expect(page.getByRole("img", { name: /line chart/ })).toBeVisible();
  await page.getByLabel("Chart type").selectOption("scatter");
  await page.locator("#chart-x").selectOption("GenreId");
  await expect(page.getByRole("img", { name: /scatter chart of n by GenreId/ })).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "GenreId" })).toBeVisible(); // the table stays
});

test("a long query can be cancelled, and the editor works afterwards", async () => {
  await setSql(page, "select count(*) from range(3000000000) a, range(3000000000) b");
  await page.getByRole("button", { name: "Run" }).click();
  await expect(page.getByRole("button", { name: "Cancel" })).toBeEnabled();
  await page.waitForTimeout(800);
  const t0 = Date.now();
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByRole("alert")).toContainText("Query cancelled.");
  expect(Date.now() - t0).toBeLessThan(5000);
  await expect(page.getByRole("button", { name: "Run" })).toBeEnabled();
  await shot(page, "09-cancelled-desktop");
  await setSql(page, "select 2 as after_cancel");
  await page.getByRole("button", { name: "Run" }).click();
  await expect(page.getByRole("columnheader", { name: "after_cancel" })).toBeVisible(); // the server is not stuck
});

test("download the whole result as CSV", async () => {
  await setSql(page, "select * from chinook.tracks order by 1");
  await page.getByRole("button", { name: "Run" }).click();
  await expect(page.getByRole("status").filter({ hasText: "rows" })).toContainText("more rows exist");
  const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download CSV" }).click()]);
  expect(download.suggestedFilename()).toBe("result.csv");
  const text = readFileSync(await download.path(), "utf8").trim().split("\n");
  expect(text[0]).toContain("TrackId");
  expect(text.length).toBeGreaterThanOrEqual(3504); // header + all 3503 rows, not the 1000 shown
});

test("save a query, reload the page, and open it again; history and tabs are kept", async () => {
  await setSql(page, "select GenreId, count(*) as n from chinook.tracks group by 1");
  await page.getByRole("button", { name: /^Saved/ }).click();
  await page.getByLabel("Save this query as").fill("Tracks per genre");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("button", { name: "Open saved query Tracks per genre" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("tab").first()).toBeVisible(); // tabs come back from this browser
  await page.getByRole("button", { name: /^Saved/ }).click();
  await page.getByRole("button", { name: "Open saved query Tracks per genre" }).click();
  await expect(editor(page)).toContainText("group by 1");
  await page.getByRole("button", { name: /^History/ }).click();
  await expect(page.getByLabel("Query history")).toContainText("after_cancel");
  await shot(page, "10-saved-history-desktop");
});

test("an older snapshot: open its rows, query as of it, compare two", async () => {
  await page.goto("/tables/e2e.versions");
  await page.getByRole("tab", { name: "Snapshot history" }).click();
  const hist = page.getByRole("table", { name: "Snapshot history" });
  await expect(hist.getByRole("row")).toHaveCount(4); // header + 3 snapshots
  const rows = hist.getByRole("button", { name: /^Rows as of snapshot/ });
  await rows.last().click(); // the oldest
  const old = page.getByRole("region", { name: /Rows as of snapshot/ });
  await expect(old.getByRole("row")).toHaveCount(4); // header + 3 rows
  // compare the oldest with the newest
  const boxes = hist.getByRole("checkbox");
  await boxes.first().check();
  await boxes.last().check();
  await page.getByRole("button", { name: "Compare the two selected" }).click();
  const diff = page.getByLabel("Changes between snapshots");
  await expect(diff).toContainText("3 → 6 rows");
  await expect(diff).toContainText("3 added");
  await expect(diff).toContainText("0 deleted");
  await shot(page, "11-snapshots-compare-desktop");
  // query as of the oldest
  await hist.getByRole("button", { name: /^Query as of snapshot/ }).last().click();
  await expect(page.getByRole("note").filter({ hasText: "as of snapshot" })).toBeVisible();
  await setSql(page, "select count(*) as n from versions");
  await page.getByRole("button", { name: "Run" }).click();
  await expect(page.getByRole("cell", { name: "3", exact: true })).toBeVisible(); // 3 rows then, 6 now
  await page.getByRole("button", { name: "Use current data" }).click();
  await page.getByRole("button", { name: "Run" }).click();
  await expect(page.getByRole("cell", { name: "6", exact: true })).toBeVisible();
  await shot(page, "12-query-as-of-desktop");
});

test("push to the local fake cloud: sign in, push, the pushed state, sign out", async () => {
  await page.goto("/tables/chinook.genres");
  await page.getByRole("tab", { name: "Push" }).click();
  await expect(page.getByText("Not signed in")).toBeVisible();
  const [popup] = await Promise.all([page.context().waitForEvent("page"), page.getByRole("button", { name: "Sign in" }).click()]);
  await popup.waitForLoadState();
  await expect(popup.locator("body")).toContainText("You can close this tab"); // the fake accounts redirected to the loopback
  await popup.close();
  await expect(page.getByText(/Signed in as device/)).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("Never pushed.")).toBeVisible();
  await page.getByRole("button", { name: "Push this table" }).click();
  await expect(page.getByText("up to date")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(/Pushed 1 snapshot/)).toBeVisible();
  await shot(page, "13-push-desktop");
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByText(/Not signed in/)).toBeVisible();
});

test("home problems link to where they are fixed", async () => {
  await nav(page).getByRole("link", { name: "Home" }).click();
  const problems = page.getByLabel("Problems to act on");
  await expect(problems).toContainText("skipped");
  await problems.getByRole("link", { name: "Fix in Folders" }).first().click();
  await expect(page.getByRole("heading", { name: "Folders" })).toBeVisible();
});

test("the same pages on a phone: the tree and the detail take turns, nothing scrolls sideways", async ({ browser }) => {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 800 } });
  const m = await ctx.newPage();
  await m.goto(LINK);
  await expect(m.getByRole("heading", { name: "Home" })).toBeVisible();
  const noSideScroll = async () => expect(await m.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  await noSideScroll();
  await shot(m, "20-home-narrow");
  // M2b: paths of more than 100 characters (Home problems, Details, Folders) wrap instead of widening the page
  const longName = await m.evaluate(() => [...document.querySelectorAll("code")].map((c) => c.textContent ?? "").find((t) => t.length > 100) ?? "");
  expect(longName.length).toBeGreaterThan(100); // the failed file with the long name is on Home
  await m.getByRole("link", { name: /^Open changed\.csv in Folders$/ }).click(); // the changed file, straight to its row
  await expect(m.getByRole("row", { name: /changed\.csv/ })).toHaveAttribute("aria-current", "location");
  await expect(m.getByText("file changed since import")).toBeVisible();
  await noSideScroll();
  await shot(m, "24-folders-focused-narrow");
  await m.goto("/tables/lng.trk");
  await m.getByRole("tab", { name: "Details" }).click();
  expect(await m.getByLabel("Source files").locator("code").first().textContent().then((t) => (t ?? "").length)).toBeGreaterThan(100);
  await noSideScroll();
  await shot(m, "25-details-long-path-narrow");
  await m.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Tables" }).click();
  await expect(m.getByRole("tree", { name: "Namespaces" })).toBeVisible();
  await noSideScroll();
  await shot(m, "21-tree-narrow");
  await m.getByLabel("Search tables, columns, tags and notes").fill("chinook tracks");
  await m.getByRole("link", { name: "tracks", exact: true }).click();
  await expect(m.getByRole("heading", { name: /chinook\.tracks/ })).toBeVisible(); // the detail comes first
  await expect(m.getByRole("tree", { name: "Namespaces" })).toBeHidden();
  await noSideScroll();
  await shot(m, "22-table-narrow");
  await m.getByRole("button", { name: "← All tables" }).click();
  await expect(m.getByRole("tree", { name: "Namespaces" })).toBeVisible();
  await m.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "SQL" }).click();
  await expect(m.getByRole("textbox", { name: "SQL query" })).toBeVisible();
  await noSideScroll();
  await shot(m, "23-sql-narrow");
  // the token link opened again in a tab that is already on the page: no "Not signed in"
  await m.evaluate(() => sessionStorage.clear());
  await m.goto("/tables");
  await expect(m.getByText(/Not signed in/)).toBeVisible();
  await m.evaluate(() => (location.hash = "#token=e2e-token")); // the same tab, only the fragment changes
  await expect(m.getByRole("tree", { name: "Namespaces" })).toBeVisible();
  await expect(m.getByText(/Not signed in/)).toHaveCount(0);
  await ctx.close();
});

test("dark theme screenshots", async () => {
  await page.getByRole("button", { name: /Theme/ }).click(); // system -> light
  await page.getByRole("button", { name: /Theme/ }).click(); // -> dark
  await page.goto("/sql");
  await setSql(page, "select GenreId, count(*) as n from chinook.tracks group by 1");
  await page.getByRole("button", { name: "Run" }).click();
  await expect(page.getByRole("columnheader", { name: "GenreId" })).toBeVisible();
  await shot(page, "14-sql-dark");
});
