import { expect, test } from "@playwright/test";
import { SAMPLE_DIR, SAMPLE_PORT } from "../playwright.config";

// "Try with sample orders" on the first screen: the three steps a person can follow, every number from a query
// that ran, then "Remove the sample" takes all of it away. The sample's files come with the app; no network.
test("the sample: see the total, load the next export, look at the earlier version, remove it", async ({ page }) => {
  await page.goto(`http://127.0.0.1:${SAMPLE_PORT}/#token=e2e-token`);
  await expect(page.getByLabel("Where your data is")).toContainText(`Your data sets are kept in ${SAMPLE_DIR}/home on this computer. Nothing is uploaded.`);
  await page.getByRole("button", { name: "Try with sample orders" }).click();

  const card = page.getByRole("region", { name: "Sample orders" });
  await expect(card).toBeVisible();
  await expect(page.getByRole("status").first()).toContainText("Everything is fine"); // the sample needs no attention
  await card.getByRole("button", { name: "Show the total" }).click();
  await expect(card).toContainText("3 orders, 6.00 USD in all.");
  await expect(card).toContainText("By customer: North 3.00, South 3.00 USD");

  await card.getByRole("button", { name: "Load the next export" }).click();
  await expect(card).toContainText("Replaced: 3 rows, now 4. The total is now 10.00 USD.");
  await expect(card).toContainText("By customer: North 3.00, South 7.00 USD");

  await card.getByRole("button", { name: "Open the earlier version" }).click();
  await expect(card).toContainText("4 orders, 10.00 USD now; 3 orders, 6.00 USD in the earlier version.");
  await expect(card.getByRole("button", { name: "Add your files" })).toBeVisible();

  // one replacement is one line in Versions
  await page.goto(`http://127.0.0.1:${SAMPLE_PORT}/data/sample_orders.orders#token=e2e-token`);
  await page.getByRole("tab", { name: "Versions" }).click();
  const lines = page.getByRole("table", { name: "Versions" }).getByRole("row");
  await expect(lines).toHaveCount(3); // header + 2 versions
  await expect(lines.nth(1)).toContainText("Replaced: 3 rows, now 4");

  await page.goto(`http://127.0.0.1:${SAMPLE_PORT}/#token=e2e-token`);
  await page.getByRole("region", { name: "Sample orders" }).getByRole("button", { name: "Remove the sample" }).click();
  const ask = page.getByRole("alertdialog", { name: "Remove the sample" });
  await expect(ask).toContainText("This deletes the folder Sample orders with its 2 data sets and their versions. Your own data is not touched.");
  await ask.getByRole("button", { name: "Remove the sample" }).click();
  await expect(page.getByText("The sample is removed.")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Add your files" })).toBeVisible(); // nothing of it is left
});
