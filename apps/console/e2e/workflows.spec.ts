import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIResponse, type Cookie } from "@playwright/test";

const credentials = { email: "admin@northstar.test", password: "RelayPay-Northstar-2026!" };

async function created(response: Promise<APIResponse>): Promise<Record<string, unknown>> {
  const settled = await response;
  expect(settled.ok(), await settled.text()).toBe(true);
  return (await settled.json()) as Record<string, unknown>;
}

let session: Cookie[] = [];
let scope = { environment: "", live: "", base: "", headers: {} as Record<string, string> };

// One sign-in for the whole file, retried: the API allows ten a minute and other journeys use them.
test.beforeAll(async ({ browser }) => {
  test.setTimeout(150_000);
  const context = await browser.newContext();
  await expect(async () => {
    const response = await context.request.post("/backend/api/session/login", { data: credentials });
    expect(response.status()).toBe(200);
  }).toPass({ intervals: [15_000], timeout: 120_000 });
  const me = await created(context.request.get("/backend/api/session/me"));
  const listed = await context.request.get("/backend/api/admin/v1/environments");
  const environments = (await listed.json()) as Array<{ id: string; type: string }>;
  const environment = environments.find((item) => item.type === "TEST")?.id ?? "";
  scope = {
    environment,
    live: environments.find((item) => item.type === "LIVE_LIKE")?.id ?? "",
    base: `/backend/api/admin/v1/environments/${environment}`,
    headers: { "X-CSRF-Token": String(me.csrfToken) },
  };
  session = await context.cookies();
  await context.close();
});

test.beforeEach(({ page }) => page.context().addCookies(session));

test("administrator works a mismatch from evidence to resolution", async ({ page }) => {
  const { environment, base, headers } = scope;
  const key = crypto.randomUUID();
  const now = Date.now();
  await created(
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

test("administrator stops a recovery case with an opt-out", async ({ page }) => {
  const { environment, base, headers } = scope;
  const key = crypto.randomUUID();
  const listed = await page.request.get(`${base}/subscriptions`);
  const subscription = ((await listed.json()) as Array<{ id: string }>)[0];
  const invoice = await created(
    page.request.post(`${base}/subscriptions/${subscription?.id}/invoices`, {
      headers, data: { externalId: `inv-${key}`, dueAt: new Date().toISOString() },
    }),
  );
  await created(
    page.request.post(`${base}/subscription-invoices/${String(invoice.id)}/failures`, {
      headers: { ...headers, "Idempotency-Key": key },
      data: {
        subscriptionId: subscription?.id, providerAttemptId: `attempt-${key}`,
        providerCode: "INSUFFICIENT_FUNDS", outcome: "VERIFIED_FAILED", evidence: { source: "e2e" },
      },
    }),
  );

  await page.goto(`/recovery?environment=${environment}`);
  await page.getByRole("table").getByRole("link").first().click();
  const stop = page.getByRole("button", { name: "Stop recovery of this invoice" });
  await stop.click();
  await page.getByRole("button", { name: "Stop recovery", exact: true }).click();
  await expect(page.getByText(/^Recovery has ended: the customer opted out/)).toBeVisible();
  await expect(stop).toHaveCount(0);
  await expect(page.getByText(/TERMINATED/).first()).toBeVisible();
});

test("payment evidence opens under the payment's own environment", async ({ page }) => {
  const { environment, live, base } = scope;
  const payments = await created(page.request.get(`${base}/operations/payments`));
  const payment = (payments.data as Array<{ id: string }>)[0]?.id ?? "";
  await page.goto(`/payments/${payment}?environment=${live}`);
  await expect(page).toHaveURL(`/payments/${payment}?environment=${environment}`);
  await expect(page.getByText("· TEST")).toBeVisible();
});
