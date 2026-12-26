import { mkdirSync, writeFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { PLAIN_DIR, PLAIN_PORT } from "../playwright.config";

// An app that was given no cloud invitation shows no cloud word, button, tab or page anywhere: on every screen,
// with a question waiting, an error on screen, and after a backup was restored. The one exception is Settings'
// closed "I have an invitation". The page talks only to the engine on 127.0.0.1.
const APP = `http://127.0.0.1:${PLAIN_PORT}`;
const H = { Authorization: "Bearer e2e-token" };
const CLOUD = /\bcloud|\bpush|sign[ -]?in\b|invitation|\bsend to\b|workspace/i;

async function words(page: Page): Promise<string> {
  await page.waitForLoadState("networkidle");
  return page.evaluate(() => {
    const out: string[] = [];
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
      const el = n.parentElement!;
      if (el.closest("details.invitation, code, pre") || !el.checkVisibility()) continue; // the one allowed place (closed); commands and paths
      out.push(n.textContent ?? "");
    }
    for (const el of Array.from(document.querySelectorAll("[aria-label], [title], button, a"))) {
      if (el.closest("details.invitation")) continue;
      out.push(el.getAttribute("aria-label") ?? "", el.getAttribute("title") ?? "");
    }
    return out.join(" ");
  });
}

test("without an invitation: no cloud word anywhere, with a question waiting, an error, and a restored backup", async ({ page }) => {
  const outside: string[] = [];
  page.on("request", (r) => { const u = new URL(r.url()); if (u.protocol !== "data:" && u.hostname !== "127.0.0.1") outside.push(r.url()); });
  const seen = async (where: string) => {
    const w = await words(page);
    const m = w.match(new RegExp(`.{0,60}(${CLOUD.source}).{0,60}`, "i"));
    expect(m?.[0] ?? "", where).toBe("");
  };

  expect(await (await page.request.get(`${APP}/api/v1/cloud`, { headers: H })).json()).toEqual({ invited: false, signed_in: false });
  await page.goto(`${APP}/#token=e2e-token`);
  await expect(page.getByRole("heading", { name: "Add your files" })).toBeVisible();
  await seen("the first screen");

  // a folder: one file waits for an answer (its dates read two ways), one imports
  const folder = `${PLAIN_DIR}/shop`;
  mkdirSync(folder, { recursive: true });
  writeFileSync(`${folder}/sales_2026-08.csv`, "Day,Orders\n08/01/2026,5\n08/05/2026,3\n");
  writeFileSync(`${folder}/customers.csv`, "id,name\n1,Anna\n2,Ben\n");
  expect((await page.request.post(`${APP}/api/v1/roots`, { headers: H, data: { path: folder } })).ok()).toBe(true);
  expect((await page.request.post(`${APP}/api/v1/sources/import`, { headers: H, data: { root: folder } })).ok()).toBe(true);

  const nav = page.getByRole("navigation", { name: "Main" });
  const everyScreen = async (when: string) => {
    await page.goto(`${APP}/`);
    await expect(page.getByRole("heading", { name: "Home" })).toBeVisible();
    await seen(`Home, ${when}`);
    await page.getByRole("link", { name: "Answer the question about sales_2026-08.csv" }).click();
    await expect(page.getByRole("form", { name: "Question about sales_2026-08.csv" })).toBeVisible();
    await seen(`the waiting question, ${when}`);
    await page.goto(`${APP}/data/folders`);
    await expect(page.getByRole("heading", { name: "Folders" })).toBeVisible();
    await seen(`Folders, ${when}`);
    await page.goto(`${APP}/data/shop.customers`);
    await expect(page.getByRole("heading", { name: "customers", exact: true })).toBeVisible();
    const tabs = page.getByRole("tab");
    for (const label of await tabs.allTextContents()) {
      await page.getByRole("tab", { name: label, exact: true }).click();
      await seen(`the data set's ${label} tab, ${when}`);
    }
    await expect(page.getByRole("tab", { name: "Cloud" })).toHaveCount(0);
    for (const [path, heading] of [["/data", "Data sets"], ["/queries", "Queries"], ["/connect", "Connect"], ["/settings", "Settings"]]) {
      await page.goto(`${APP}${path}`);
      await expect(page.getByRole("heading", { name: heading, exact: true }).first()).toBeVisible();
      await seen(`${heading}, ${when}`);
    }
  };
  await everyScreen("a question waiting");

  // an error on screen
  await page.goto(`${APP}/queries`);
  const editor = page.locator(".cm-content").first();
  await editor.click();
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.type("SELECT * FROM no_such_table");
  await page.getByRole("button", { name: /^Run/ }).first().click();
  await expect(page.getByRole("alert").first()).toBeVisible();
  await seen("Queries with an error");

  // a backup, restored from Settings: the result stays on screen
  const made = await (await page.request.post(`${APP}/api/v1/backup`, { headers: H, data: { path: `${PLAIN_DIR}/backups`, make: true } })).json();
  await page.goto(`${APP}/settings`);
  await page.getByLabel("Backup folder").fill(made.folder);
  await page.getByRole("button", { name: "Choose a backup…" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Replace my data" }).click();
  await expect(page.getByText(/Restored the state of/)).toBeVisible({ timeout: 30_000 });
  await seen("Settings after the restore");
  await everyScreen("after the restore");

  expect(outside).toEqual([]);
});
