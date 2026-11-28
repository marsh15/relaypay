import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

const fixtures = resolve(__dirname, "../../../examples/reconcile");

test("administrator compares synthetic settlement and order exports", async ({ page }) => {
  await page.goto("/reconcile");
  await expect(page).toHaveURL(/\/login\?next=(?:\/|%2F)reconcile$/i);
  await page.getByLabel("Administrator email").fill("admin@northstar.test");
  await page.getByLabel("Password").fill("RelayPay-Northstar-2026!");
  await page.getByRole("button", { name: "Sign in" }).click();

  await expect(page).toHaveURL(/\/reconcile$/);
  await expect(page.getByRole("heading", { name: "Seller reconciliation", level: 1 })).toBeVisible();
  await expect(page.getByRole("navigation").getByRole("link", { name: "Reconcile" })).toBeVisible();
  await page.getByLabel("Settlement CSV").setInputFiles(resolve(fixtures, "settlement.csv"));
  await page.getByLabel("Orders CSV").setInputFiles(resolve(fixtures, "orders.csv"));
  await page.getByLabel("Settlement format").selectOption("mapping");
  await page.getByLabel("Mapping JSON").setInputFiles(resolve(fixtures, "mapping.example.json"));
  await page.getByRole("button", { name: "Compare files" }).click();

  await expect(page.getByText("9 findings", { exact: true })).toBeVisible();
  const table = page.getByRole("table", { name: "Reconciliation findings" });
  const rows = table.locator("tbody tr");
  const expected = JSON.parse(readFileSync(resolve(fixtures, "expected_findings.json"), "utf8")) as [
    exception: string,
    reference: string,
    side: string,
  ][];
  await expect(rows).toHaveCount(expected.length);
  for (const [index, [exception, reference, side]] of expected.entries()) {
    const row = rows.nth(index);
    await expect(row.getByRole("rowheader", { name: exception, exact: true })).toBeVisible();
    await expect(row.getByRole("cell", { name: reference, exact: true })).toBeVisible();
    await expect(row.getByRole("cell", { name: side, exact: true })).toBeVisible();
  }

  const desktopAccessibility = await new AxeBuilder({ page }).analyze();
  expect(desktopAccessibility.violations).toEqual([]);
  await page.setViewportSize({ width: 320, height: 900 });
  const mobileAccessibility = await new AxeBuilder({ page }).analyze();
  expect(mobileAccessibility.violations).toEqual([]);

  const header = "reference,type,amount,fee,tax,date,status\n";
  await page.getByLabel("Settlement format").selectOption("generic");
  await page.getByLabel("Settlement CSV").setInputFiles({
    name: "settlement.csv", mimeType: "text/csv",
    buffer: Buffer.from(`${header}preview_1,payment,100.00,,,,captured\n`),
  });
  await page.getByLabel("Orders CSV").setInputFiles({
    name: "orders.csv", mimeType: "text/csv",
    buffer: Buffer.from(`${header}preview_1,payment,100.00,2.36,0.42,2026-10-01,captured\n`),
  });
  await page.getByRole("button", { name: "Compare files" }).click();
  await expect(page.getByText("No discrepancies in the checks that ran.")).toBeVisible();
  await page.getByText("Coverage notes and skipped checks").click();
  for (const field of ["fee", "tax", "date"]) {
    await expect(page.getByText(`skipped for 1 matched payment with missing ${field} values`)).toBeVisible();
  }
});
