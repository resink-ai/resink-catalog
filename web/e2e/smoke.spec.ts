import { execFileSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";

const LINK = "/#token=e2e-token"; // what `serve` prints
const EXPORTS = "/tmp/resink-e2e/exports";

/** Data in the sidebar, then Data sets or Folders inside it. */
async function openData(page: Page, part: "Data sets" | "Folders") {
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: /^Data/ }).click();
  await page.getByRole("navigation", { name: "Data" }).getByRole("link", { name: part }).click();
  await expect(page.getByRole("heading", { name: part })).toBeVisible();
}

/** On the Data sets page: expand the folder in the tree (if it is not already) and open the data set. */
async function openTable(page: Page, namespace: string, table: string) {
  const tree = page.getByRole("tree", { name: "Folders" });
  const ns = tree.getByRole("button", { name: new RegExp(`^${namespace}, `) });
  if ((await ns.getAttribute("aria-expanded")) !== "true") await ns.click();
  await tree.getByRole("link", { name: table, exact: true }).click();
  await expect(page.getByRole("heading", { name: table, exact: true })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Where this is" })).toContainText(namespace);
}

test("a folder of exports becomes tables you can inspect and query, in both themes", async ({ page }) => {
  // the API needs the token; it travels in the link's fragment, is removed from the address bar, and is never a cookie
  const nav = page.getByRole("navigation", { name: "Main" });
  expect((await page.request.get("/api/v1/tables")).status()).toBe(401);
  await page.goto(LINK);
  await expect(page.getByRole("heading", { name: "Add your files" })).toBeVisible(); // no data yet: the first page has one thing to do
  await expect(page).toHaveURL(/\/$/);
  expect(await page.context().cookies()).toEqual([]);
  await expect(page.getByText(/Your files stay on this computer/)).toBeVisible();
  await page.getByRole("button", { name: "Add your files" }).click(); // never greyed out: with nothing typed it says what is missing
  await expect(page.getByText("Type the place of a folder or a file first.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Choose a folder" })).toHaveCount(0); // a plain browser cannot open the system's window
  await openData(page, "Data sets");
  await expect(page).toHaveURL(/\/data$/);
  await expect(page.getByText(/^No data yet\. Add a folder/)).toBeVisible();

  // L2.1 browse folders: add the folder, see every file proposed, nothing imported yet
  await openData(page, "Folders");
  await page.getByLabel("Folder on this computer").fill(EXPORTS);
  await page.getByRole("button", { name: "Find files" }).click();
  await expect(page.getByRole("status")).toContainText("50 files found, 1 file left aside (see why below)");
  await expect(page.getByRole("row")).toHaveCount(51); // header + 50 files; the sample set's _expected.json is listed apart
  await page.getByText("Not imported: 1, and why").click();
  await expect(page.getByRole("list", { name: /^Not imported from/ })).toContainText("_expected.json");
  await openData(page, "Data sets");
  await expect(page.getByText("No data yet.")).toBeVisible();

  // L2.2 change an inferred column type, then import
  await openData(page, "Folders");
  const row = page.getByRole("row", { name: /thousands_a\.csv/ });
  await row.getByRole("button", { name: "Review" }).click();
  const review = page.getByRole("region", { name: "Review thousands_a.csv" });
  await expect(review.getByLabel("Type of amount")).toHaveValue("decimal(18,2)");
  await review.getByLabel("Type of amount").selectOption("string");
  await expect(review.getByText("guessed exact number, 2 decimals")).toBeVisible();
  await review.getByRole("button", { name: "Import this file" }).click();
  try {
    await expect(page.getByRole("status")).toContainText("1 imported, 0 failed");
  } catch (e) {
    // say WHY the import failed (the page shows the server's reason in its alert) instead of only that it did
    const why = await page.getByRole("alert").allInnerTexts();
    throw new Error(`${(e as Error).message}\nthe page's alert says: ${why.join(" | ") || "(no alert)"}`);
  }

  // L2.1 rows, columns, versions
  await openData(page, "Data sets");
  await openTable(page, "exports", "thousands_a");
  await expect(page.getByRole("columnheader", { name: "amount" })).toBeVisible(); // Rows comes first
  await expect(page.getByRole("row")).toHaveCount(9); // header + 8 rows
  await page.getByRole("tab", { name: "Columns" }).click();
  await expect(page.getByRole("row", { name: /^amount text/ })).toBeVisible(); // changed to text before the import
  await page.getByRole("tab", { name: "Versions" }).click();
  await expect(page.getByRole("cell", { name: "rows added" })).toBeVisible();

  // L2.3 Queries
  await nav.getByRole("link", { name: "Queries" }).click();
  await page.getByLabel("SQL query").fill("select count(*) as n from exports.thousands_a");
  await page.getByLabel("SQL query").press("Control+Enter");
  await expect(page.getByRole("cell", { name: "8", exact: true })).toBeVisible();
  await page.getByLabel("SQL query").fill("drop table exports.thousands_a");
  await page.getByRole("button", { name: "Run" }).click();
  await expect(page.getByRole("alert")).toContainText("read-only");

  // L3: an AI writes a tag and a note through the real MCP stdio server; the note shows, marked as the AI's; the tag stays hidden
  execFileSync("uv", ["run", "python", "tests/mcp_seed.py", "/tmp/resink-e2e/home", "exports.thousands_a"], { cwd: ".." });
  await openData(page, "Data sets");
  await openTable(page, "exports", "thousands_a");
  await page.getByRole("tab", { name: /^Notes/ }).click();
  await expect(page.getByText("finance")).toHaveCount(0);
  const aiNote = page.locator("li.note.ai", { hasText: "one row per invoice line" });
  await expect(aiNote).toBeVisible();
  await expect(aiNote.getByLabel("written by ai")).toBeVisible();
  await page.getByLabel("Note", { exact: true }).fill("Checked against the invoices.");
  await page.getByRole("button", { name: "Add note" }).click();
  await expect(page.locator("li.note.user", { hasText: "Checked against" }).getByLabel("written by you")).toBeVisible();

  // L2.4 both themes: the page colours really change
  const bg = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  await page.emulateMedia({ colorScheme: "light" });
  const light = await bg();
  await page.emulateMedia({ colorScheme: "dark" });
  const dark = await bg();
  expect(light).not.toBe(dark); // the system theme follows the OS
  await page.getByRole("button", { name: /Theme/ }).click(); // -> light, forced
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  expect(await bg()).toBe(light);
  await page.getByRole("button", { name: /Theme/ }).click(); // -> dark, forced
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  expect(await bg()).toBe(dark);
  await page.reload(); // the choice survives a reload
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});

test("the main screens at desktop width, a file that waits for an answer, and no errors or outside requests", async ({ page }) => {
  const problems: string[] = [];
  page.on("console", (m) => { if (m.type() === "error" || m.type() === "warning") problems.push(`console ${m.type()}: ${m.text()}`); });
  page.on("pageerror", (e) => problems.push(`page error: ${e.message}`));
  page.on("request", (r) => { const u = new URL(r.url()); if (u.protocol !== "data:" && u.hostname !== "127.0.0.1") problems.push(`outside request: ${r.url()}`); });
  await page.setViewportSize({ width: 1024, height: 768 }); // the smallest desktop window
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto(LINK);
  const nav = page.getByRole("navigation", { name: "Main" });
  const side = page.getByRole("complementary");
  await expect(page.getByRole("heading", { name: "Home" })).toBeVisible();
  await expect(nav.getByRole("link")).toHaveText(["Home", /^Data/, "Queries", "Connect", "Settings"]); // no place without a screen
  await expect(nav.getByRole("link", { name: "Home" })).toHaveAttribute("aria-current", "page");
  await expect(page.locator("main .home-status")).toContainText("Everything is fine"); // the sample's skipped _expected.json is information
  await expect(side.getByRole("button", { name: /needs? attention/ })).toHaveCount(0); // not counted in the health box either

  // a folder whose dates can be read two ways: that file waits and asks; the rest imports
  const folder = "/tmp/resink-e2e/asks";
  mkdirSync(folder, { recursive: true });
  writeFileSync(`${folder}/sales_2026-08.csv`, "Day,Orders\n08/01/2026,5\n08/05/2026,3\n");
  writeFileSync(`${folder}/customers.csv`, "id,name\n1,Anna\n2,Ben\n");
  await openData(page, "Folders");
  await page.getByLabel("Folder on this computer").fill(folder);
  await page.getByRole("button", { name: "Find files" }).click();
  await expect(page.getByRole("status")).toContainText("2 files found");
  await page.getByRole("region", { name: folder }).getByRole("button", { name: "Import 2 files" }).click();
  await expect(page.getByRole("status")).toContainText("1 waiting for your answer");
  await expect(side.getByRole("button", { name: /1 file needs attention/ })).toBeVisible(); // the waiting file
  await expect(nav.getByRole("link", { name: /^Data/ })).toContainText("1");
  await expect(page.getByRole("group", { name: "Question about sales_2026-08.csv" })).toContainText("Recommended because"); // also asked in Folders

  // Home lists the waiting file first and links to its question, which opens as its own panel; answered by keyboard
  await nav.getByRole("link", { name: "Home" }).click();
  await expect(page.locator("main .home-status")).toContainText("1 file needs attention");
  await page.getByRole("link", { name: "Answer the question about sales_2026-08.csv" }).click();
  await expect(page).toHaveURL(/\/data\/question\/\d+$/);
  const panel = page.getByRole("form", { name: "Question about sales_2026-08.csv" });
  await expect(panel.getByText("From the file")).toBeVisible();
  await expect(panel).toContainText("Recommended because");
  const picked = panel.getByRole("radio", { checked: true });
  await expect(picked).toHaveCount(1); // the engine's recommendation, chosen for you
  await picked.focus();
  await page.keyboard.press("Tab");
  await expect(panel.getByRole("button", { name: "Use this answer" })).toBeFocused();
  await page.keyboard.press("Enter");
  const happened = page.getByRole("region", { name: "What happened" });
  await expect(happened).toContainText("sales_2026-08.csv");
  await expect(happened).toContainText(/2 rows/);
  await expect(side.getByRole("button", { name: /needs? attention/ })).toHaveCount(0); // nothing left to act on

  // every place, by keyboard: the sidebar links come first after the skip link
  await page.goto("/");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to the page" })).toBeFocused();
  for (const [place, heading] of [["Home", "Home"], [/^Data/, "Data sets"], ["Queries", "Queries"], ["Settings", "Settings"]] as const) {
    await nav.getByRole("link", { name: place }).focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
    await expect(nav.getByRole("link", { name: place })).toHaveAttribute("aria-current", "page");
  }
  await page.getByRole("radio", { name: /Dark/ }).check();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.getByRole("radio", { name: /Follow the system/ }).check();
  await expect(page.locator("html")).not.toHaveAttribute("data-theme");

  // nothing makes the desktop window scroll sideways
  // the old addresses still lead to the right place; and no visible word of the engine outside For developers
  for (const [path, now] of [["/", "/"], ["/tables/asks.customers", "/data/asks.customers"], ["/folders", "/data/folders"], ["/sql", "/queries"], ["/settings", "/settings"]]) {
    await page.goto(path);
    await expect(page).toHaveURL(new RegExp(`${now.replace(/[.]/g, "\\.")}$`));
    await expect(nav).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(await page.evaluate(() => document.documentElement.scrollWidth), path).toBeLessThanOrEqual(1024);
    const words = await page.evaluate(() => {
      const out: string[] = [];
      const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      for (let n = walk.nextNode(); n; n = walk.nextNode()) {
        const el = n.parentElement!;
        if (el.closest("details.dev, .cm-editor, code, table.data, option") || !el.checkVisibility()) continue; // data, SQL and developer details may say anything
        out.push(n.textContent ?? "");
      }
      return out.join(" ");
    });
    expect(words, path).not.toMatch(/namespace|snapshot|iceberg|\bmcp\b|schema|\btags?\b/i);
  }
  expect(problems).toEqual([]);
});
