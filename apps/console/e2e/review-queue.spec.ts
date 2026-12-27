import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { Merchant, provider, signIn, type Operator } from "./support";

let operator: Operator;

test.beforeAll(async ({ browser }) => {
  test.setTimeout(150_000);
  operator = await signIn(browser);
});

test.beforeEach(({ page }) => page.context().addCookies(operator.cookies));
// Restores the simulator's default behaviour, whatever the journey's result.
test.afterEach(({ request }) => provider(request, "chaos", { enabled: false }));

test("administrator clears an operation the provider answered badly", async ({ page }) => {
  const merchant = await Merchant.create(page.request, operator);
  const payment = await merchant.authorised(54_321);
  await merchant.captureWithoutAnAnswer(payment);

  await page.goto(`/operations?environment=${operator.environment}`);
  await page.getByRole("complementary", { name: "Waiting for review" }).getByRole("link").click();
  await expect(page.getByRole("heading", { name: "Review queue", level: 1 })).toBeVisible();
  const item = page.getByRole("listitem").filter({ has: page.getByRole("link", { name: payment }) });
  await expect(item.getByRole("heading")).toHaveText("Capture of ₹543.21");
  await expect(item).toContainText("Answer failed verification.");

  await page.route("**/retry_lookup", (route) => route.abort());
  await item.getByRole("button", { name: "Retry status lookup" }).click();
  await item.getByRole("button", { name: "Confirm lookup" }).click();
  await expect(item.getByRole("status")).toContainText("it may have been recorded");
  await expect(item.getByRole("button", { name: "Retry status lookup" })).toBeFocused();
  await page.unroute("**/retry_lookup");

  await item.getByRole("button", { name: "Retry status lookup" }).click();
  await item.getByRole("button", { name: "Confirm lookup" }).click();
  await expect(item.getByRole("status")).toHaveText("The provider confirmed success. The operation left review.");
  await expect(item.getByRole("status")).toBeFocused();
  await expect(item.getByRole("button", { name: "Retry status lookup" })).toHaveCount(0);
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

  await page.reload();
  await expect(page.getByRole("heading", { name: "Payouts waiting for the bank" })).toBeVisible();
  await expect(page.getByRole("link", { name: payment })).toHaveCount(0);
  await page.setViewportSize({ width: 320, height: 900 });
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
