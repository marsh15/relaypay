import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { answer, type Operator, signIn } from "./support";

let operator: Operator;

test.beforeAll(async ({ browser }) => {
  test.setTimeout(150_000);
  operator = await signIn(browser);
});
test.beforeEach(({ page }) => page.context().addCookies(operator.cookies));

test("administrator works a mismatch from evidence to resolution", async ({ page }) => {
  const { environment, base, headers } = operator;
  const key = crypto.randomUUID();
  const now = Date.now();
  await answer(
    page.request.post(`${base}/statement-imports`, {
      headers,
      multipart: {
        provider: "PAYMENT_PROVIDER",
        sourceReference: `e2e-${key}`,
        sourceFormat: "JSON",
        periodStart: new Date(now - 60_000).toISOString(),
        periodEnd: new Date(now + 60_000).toISOString(),
        statement: {
          name: "statement.json",
          mimeType: "application/json",
          buffer: Buffer.from(
            JSON.stringify({
              items: [{
                providerItemId: key, stableKey: `capture:${key}`, operationKind: "CAPTURE",
                amount: 12_345, currency: "INR", status: "SUCCEEDED", occurredAt: new Date(now).toISOString(),
              }],
            }),
          ),
        },
      },
    }),
  );

  await expect(async () => {
    await page.goto(`/mismatches?environment=${environment}&status=OPEN`);
    // The statement covers a minute of other payments too, so pick the kind this item causes.
    await page.getByRole("row", { name: /MISSING INTERNAL TRANSACTION/ }).first().getByRole("link").click({ timeout: 2_000 });
    await expect(page.getByText(key, { exact: true })).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 60_000 });
  await expect(page.getByRole("row", { name: /Provider statement/ })).toContainText("₹123.45");
  await expect(page.getByRole("row", { name: /RelayPay record/ })).toContainText("No record");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

  await expect(page.getByRole("button", { name: "Acknowledge mismatch" })).toBeDisabled();
  await page.getByLabel("Acknowledgement note").fill("Provider item has no RelayPay operation");
  await page.getByRole("button", { name: "Acknowledge mismatch" }).click();
  await page.getByLabel("Resolution note").fill("Raised with the provider");
  await page.getByRole("button", { name: "Resolve mismatch" }).click();
  await expect(page.getByText("Raised with the provider", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /mismatch$/ })).toHaveCount(0);
  await page.getByRole("button", { name: "Record current evidence" }).click();
  await expect(page.getByText(/^Version 2, recorded/)).toBeVisible();
});

test("payment evidence opens under the payment's own environment", async ({ page }) => {
  const { environment, base } = operator;
  const listed = await page.request.get("/backend/api/admin/v1/environments");
  const environments = (await listed.json()) as Array<{ id: string; type: string }>;
  const live = environments.find((item) => item.type === "LIVE_LIKE")?.id ?? "";
  const payments = await answer(page.request.get(`${base}/operations/payments`));
  const payment = (payments.data as Array<{ id: string }>)[0]?.id ?? "";
  await page.goto(`/payments/${payment}?environment=${live}`);
  await expect(page).toHaveURL(`/payments/${payment}?environment=${environment}`);
  await expect(page.getByText("· TEST")).toBeVisible();
});
