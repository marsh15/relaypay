import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext } from "@playwright/test";
import { answer, Merchant, signIn, type Operator } from "./support";

const hour = 3_600_000;
let operator: Operator;

test.beforeAll(async ({ browser }) => {
  test.setTimeout(150_000);
  operator = await signIn(browser);
});

test.beforeEach(({ page }) => page.context().addCookies(operator.cookies));

/** A new capture, and the millisecond in which RelayPay recorded it. */
async function capturedPayment(request: APIRequestContext) {
  const merchant = await Merchant.create(request, operator);
  const payment = await merchant.authorised(45_600);
  await merchant.capture(payment);
  const listed = await answer(request.get(`${operator.base}/operations/provider-operations?limit=25`));
  const operations = listed.data as Array<{ kind: string; paymentIntentId: string; createdAt: string }>;
  const capture = operations.find((item) => item.kind === "CAPTURE" && item.paymentIntentId === payment)!;
  return { payment, recorded: Date.parse(capture.createdAt) };
}

/** Imports a statement of one capture, dated `late` milliseconds after RelayPay recorded it. */
async function importStatement(request: APIRequestContext, late: number): Promise<string> {
  const { payment, recorded } = await capturedPayment(request);
  const reference = `journey-${crypto.randomUUID()}`;
  const params = new URLSearchParams({
    sourceReference: reference,
    periodStart: new Date(recorded).toISOString(),
    periodEnd: new Date(recorded + late + 1).toISOString(),
  });
  const header = "providerItemId,stableKey,operationKind,amount,currency,status,occurredAt";
  const item = [reference, `capture:${payment}`, "CAPTURE", 45_600, "INR", "SUCCEEDED", new Date(recorded + late).toISOString()];
  await answer(
    request.post(`${operator.base}/statement-imports/stream?${params}`, {
      headers: { ...operator.headers, "Content-Type": "text/csv" },
      data: `${header}\n${item.join(",")}\n`,
    }),
  );
  return reference;
}

test("the runs say what an empty list of mismatches means", async ({ page }) => {
  const listed = await page.request.get("/backend/api/admin/v1/environments");
  const environments = (await listed.json()) as Array<{ id: string; type: string }>;
  const live = environments.find((item) => item.type === "LIVE_LIKE")?.id;
  await page.goto(`/mismatches?environment=${live}`);
  await expect(page.getByRole("heading", { name: "Nothing has been compared" })).toBeVisible();

  const reference = await importStatement(page.request, 0);
  const run = page.getByLabel("Scrollable reconciliation runs table").getByRole("row", { name: new RegExp(reference) });
  await expect(async () => {
    await page.goto(`/mismatches?environment=${operator.environment}`);
    await expect(run).toContainText("COMPLETED", { timeout: 2_000 });
  }).toPass({ timeout: 60_000 });
  await expect(run.getByRole("cell").nth(2)).toHaveText("1 of 1");
  await expect(run.getByRole("cell").nth(3)).toHaveText("1");
  await expect(run.getByRole("cell").nth(4)).toHaveText("0");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

  // Other statements may not have matched, so the answer is about this one.
  await page.getByLabel("Statement", { exact: true }).selectOption({ label: reference });
  await page.getByRole("button", { name: "Apply filter" }).click();
  await expect(page.getByRole("heading", { name: "This statement matched" })).toBeVisible();
});

test("a late statement item shows both times and the gap", async ({ page }) => {
  const reference = await importStatement(page.request, 26 * hour);

  await expect(async () => {
    await page.goto(`/mismatches?environment=${operator.environment}&status=OPEN`);
    await page.getByRole("link", { name: "TIMING" }).first().click({ timeout: 2_000 });
    await expect(page.getByRole("link", { name: reference, exact: true })).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 60_000 });

  await expect(page.getByText("The provider dates it 1 day 2 hours after RelayPay recorded it.")).toBeVisible();
  await expect(page.getByRole("row", { name: /Provider statement/ })).toContainText("UTC");
  await expect(page.getByRole("row", { name: /RelayPay record/ })).toContainText("UTC");
  await page.setViewportSize({ width: 320, height: 900 });
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
