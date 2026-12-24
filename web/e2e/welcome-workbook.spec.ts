import { execFileSync } from "node:child_process";
import { expect, test } from "@playwright/test";
import { WELCOME_DIR, WELCOME_PORT } from "../playwright.config";

// A person whose first step is to drop one Excel file on Welcome gets its data: every sheet that holds data is
// imported, the others are left aside and say why. The workbook is built here (tests/xlsx_book.py); no real data.
const BOOK = `${WELCOME_DIR}/files/orders_2026-10.xlsx`;
const WRITE = `
import sys
sys.path.insert(0, "tests")
from pathlib import Path
from xlsx_book import Book, rows
(Book()
 .sheet("Orders", rows([["order", "shop", "amount"], ["o1", "Main", 10.5], ["o2", "Main", 11.25], ["o3", "Park", 7]]))
 .sheet("Items", rows([["order", "sku", "qty"], ["o1", "00412", 2], ["o2", "00418", 1]]))
 .sheet("Old", rows([["a"], [1]]), state="hidden")
 .write(Path(sys.argv[1])))
`;

test("one workbook dropped on Welcome: its sheets are imported and their rows can be seen", async ({ page }) => {
  execFileSync("uv", ["run", "python", "-c", WRITE, BOOK], { cwd: ".." });
  await page.goto(`http://127.0.0.1:${WELCOME_PORT}/#token=e2e-token`);
  await expect(page.getByRole("heading", { name: "Add your files" })).toBeVisible();
  // what the desktop app sends when a file is dropped on its window
  await page.evaluate((path) => window.dispatchEvent(new CustomEvent("resink:paths-dropped", { detail: [path] })), BOOK);
  const done = page.getByRole("region", { name: "What happened" });
  await expect(done).toContainText("orders_2026-10.xlsx: 2 sheets imported, 1 sheet left aside");
  await expect(done).toContainText("orders_2026-10.xlsx, sheet \"Orders\" imported as a new data set: 3 rows into orders");
  await expect(done).toContainText("orders_2026-10.xlsx, sheet \"Items\" imported as a new data set: 2 rows into items");
  await expect(done).toContainText("orders_2026-10.xlsx, sheet \"Old\" left aside");
  await expect(done).toContainText("hidden in Excel");
  await done.getByRole("link", { name: "orders", exact: true }).click();
  await expect(page.getByRole("heading", { name: "orders", exact: true })).toBeVisible();
  await expect(page.getByRole("row")).toHaveCount(4); // header + 3 rows
  await expect(page.getByRole("row", { name: /o2 Main 11\.25/ })).toBeVisible();
});
