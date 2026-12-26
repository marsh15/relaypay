import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { answer, Merchant, provider, signIn, type Operator } from "./support";

let operator: Operator;

test.beforeAll(async ({ browser }) => {
  test.setTimeout(150_000);
  operator = await signIn(browser);
});

test.beforeEach(({ page }) => page.context().addCookies(operator.cookies));

async function find(page: Page, record: string) {
  await page.getByLabel("Find a record", { exact: true }).getByRole("textbox").fill(record);
  await page.getByRole("button", { name: "Open", exact: true }).click();
}

test("a partly captured payment is found by its reference and never shown as fully captured", async ({ page }) => {
  const merchant = await Merchant.create(page.request, operator);
  const reference = `order-${crypto.randomUUID()}`;
  const payment = await merchant.authorised(100_000, reference);
  const capture = await merchant.capture(payment, 60_000);

  await page.goto(`/lab?environment=${operator.environment}`);
  await find(page, reference);
  const row = page.getByRole("row", { name: new RegExp(reference) });
  await expect(row.getByRole("cell")).toContainText([reference, /captured/, "₹1,000.00", "₹600.00", /UTC/]);
  await row.getByRole("link").click();

  const summary = page.getByRole("region", { name: "Capture finalized" });
  await expect(summary).toContainText("₹600.00 captured of ₹1,000.00 ordered");
  await expect(page.getByText("The capture was sent with one key")).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

  // From the money to its journal and back.
  await page.getByRole("region", { name: "Immutable ledger" }).getByRole("link").first().click();
  await expect(page.getByRole("heading", { name: "Capture journal", level: 1 })).toBeVisible();
  await page.getByRole("link", { name: reference }).click();
  await expect(page).toHaveURL(new RegExp(`/payments/${payment}`));

  // Any id a person may hold leads to the payment it belongs to.
  await page.goto(`/lab?environment=${operator.environment}`);
  await find(page, String(capture.operationId));
  await expect(page.getByRole("heading", { name: "Payment evidence" })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/payments/${payment}`));
  await find(page, `cap_${"0".repeat(32)}`);
  await expect(page.getByRole("heading", { name: "Nothing found" })).toBeVisible();
});

test("a capture without a verified result is not hidden behind the payment's status", async ({ page }) => {
  const merchant = await Merchant.create(page.request, operator);
  const reference = `order-${crypto.randomUUID()}`;
  const payment = await merchant.authorised(54_321, reference);
  try {
    await merchant.captureWithoutAnAnswer(payment);
  } finally {
    await provider(page.request, "chaos", { enabled: false });
  }

  await page.goto(`/payments?environment=${operator.environment}&merchantReference=${reference}`);
  const row = page.getByRole("row", { name: new RegExp(reference) });
  await expect(row).toContainText("Capture result not verified");
  await row.getByRole("link").click();
  const summary = page.getByRole("region", { name: "Capture result not verified" });
  await expect(summary).toContainText("₹543.21 may already have been taken from the customer.");
  await expect(summary).toContainText("a person has to ask the provider");
  await expect(summary.getByRole("listitem").first()).toHaveText("0captures");
  await summary.getByRole("link", { name: "See what was sent" }).click();
  await expect(page.getByRole("button", { name: "Retry status lookup" })).toBeInViewport();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("an administrator revokes a leaked key found by its prefix", async ({ page }) => {
  const name = `Leaked ${crypto.randomUUID()}`;
  const key = await answer(
    page.request.post(`${operator.base}/api-keys`, {
      headers: operator.headers, data: { name, scopes: ["payments:read"] },
    }),
  );
  const merchantCall = () =>
    page.request.get("http://localhost:8000/api/v2/payment_intents", {
      headers: { Authorization: `Bearer ${String(key.secret)}` },
    });
  expect((await merchantCall()).status()).toBe(200);

  await page.goto(`/operations?environment=${operator.environment}&resource=api-keys`);
  const row = page.getByRole("row", { name: new RegExp(name) });
  await expect(row).toContainText(String(key.secret).split(".")[0]);
  await row.getByRole("button", { name: "Revoke key" }).click();
  await row.getByRole("button", { name: "Cancel" }).click();
  expect((await merchantCall()).status()).toBe(200);
  await row.getByRole("button", { name: "Revoke key" }).click();
  await row.getByRole("button", { name: "Revoke now" }).click();
  await expect(row.getByText("Revoked. The key is refused from now on.")).toBeVisible();
  expect((await merchantCall()).status()).toBe(401);
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
