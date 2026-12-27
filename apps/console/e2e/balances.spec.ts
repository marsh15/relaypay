import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { answer, Merchant, signIn, type Operator } from "./support";

let operator: Operator;
let accountPath: string;

test.beforeAll(async ({ browser }) => {
  test.setTimeout(150_000);
  operator = await signIn(browser);
});

test.beforeEach(({ page }) => page.context().addCookies(operator.cookies));

/** Opens the default merchant account from the list of balances. */
async function openDefaultAccount(page: Page) {
  const listed = await page.request.get(`${operator.base}/merchant-accounts`);
  const accounts = (await listed.json()) as Array<{ id: string; name: string; isDefault: boolean }>;
  const account = accounts.find((item) => item.isDefault)!;
  accountPath = `${operator.base}/merchant-accounts/${account.id}`;
  await page.goto(`/balances?environment=${operator.environment}`);
  await page.getByRole("link", { name: account.name, exact: true }).click();
  await expect(page.getByRole("heading", { name: account.name, level: 1 })).toBeVisible();
}

const amountOf = (page: Page, balance: string) =>
  page.getByLabel("Balance of this account").getByRole("row", { name: new RegExp(`^${balance} `) }).getByRole("cell").last();

test("administrator settles what is pending", async ({ page }) => {
  const merchant = await Merchant.create(page.request, operator);
  await merchant.capture(await merchant.authorised(1_234_500));
  await openDefaultAccount(page);
  await expect(amountOf(page, "Pending")).not.toHaveText("₹0.00");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

  // An answer that never arrives must not read as a failure, and the repeat must not settle twice.
  await page.route("**/settlements", (route) => route.abort());
  await page.getByRole("button", { name: "Settle pending balance" }).click();
  await page.getByRole("button", { name: "Confirm settlement" }).click();
  const outcome = page.getByRole("region", { name: "Balance", exact: true }).getByRole("status");
  await expect(outcome).toContainText("it cannot be recorded twice");
  await page.unroute("**/settlements");

  await page.getByRole("button", { name: "Settle pending balance" }).click();
  await page.getByRole("button", { name: "Confirm settlement" }).click();
  await expect(outcome).toContainText(/^Settled ₹[\d,.]+ from \d+ captures?\.$/);
  await expect(outcome).toBeFocused();
  await expect(amountOf(page, "Pending")).toHaveText("₹0.00");

  const settled = page.getByLabel("Scrollable balance entries table").getByRole("row", { name: /SETTLEMENT/ }).first();
  await settled.getByRole("link", { name: "SETTLEMENT" }).click();
  await expect(page).toHaveURL(/\/ledger\/jrn_/);
});

test("administrator adds a fee version and the next capture pays it", async ({ page }) => {
  await openDefaultAccount(page);
  const fees = page.getByRole("region", { name: "Platform fee" });
  try {
    await fees.getByText("Add a fee version").click();
    await fees.getByLabel("Fee rate (%)").fill("two");
    await fees.getByLabel("Lowest fee (₹, optional)").fill("30");
    await fees.getByLabel("Highest fee (₹, optional)").fill("20");
    await fees.getByRole("button", { name: "Add fee version" }).click();
    await expect(fees.getByLabel("Fee rate (%)")).toBeFocused();
    await expect(fees.getByText("Enter 0 to 100, with at most two decimals.")).toBeVisible();
    await expect(fees.getByText("This is below the lowest fee.")).toBeVisible();

    await fees.getByLabel("Fee rate (%)").fill("2.5");
    await fees.getByLabel("Fixed fee (₹)").fill("3");
    await fees.getByLabel("Lowest fee (₹, optional)").fill("");
    await fees.getByLabel("Highest fee (₹, optional)").fill("");
    await fees.getByLabel("Example capture (₹)").fill("1,000");
    // 2.5% of ₹1,000 is ₹25; with ₹3 fixed the fee is ₹28, and 18% GST on it is ₹5.04.
    await expect(fees.getByRole("row", { name: /^New version/ })).toHaveText(/₹28\.00.*₹5\.04.*₹966\.96/);
    await fees.getByRole("button", { name: "Add fee version" }).click();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    await fees.getByRole("button", { name: "Confirm version" }).click();
    await expect(fees.getByText(/^Version \d+ added\./)).toBeVisible();
    await expect(fees.getByRole("row", { name: /IN EFFECT/i })).toContainText("2.50% + ₹3.00");

    const merchant = await Merchant.create(page.request, operator);
    const reference = `fee-${crypto.randomUUID()}`;
    await merchant.capture(await merchant.authorised(100_000, reference));
    await page.reload();
    const entries = page.getByLabel("Scrollable balance entries table");
    await expect(entries.getByRole("row", { name: reference })).toContainText("+₹966.96");
    await page.setViewportSize({ width: 320, height: 900 });
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  } finally {
    // Other journeys on this database expect captures without a fee.
    await answer(
      page.request.post(`${accountPath}/fee-schedules`, {
        headers: { ...operator.headers, "Idempotency-Key": crypto.randomUUID() },
        data: { mdrBps: 0 },
      }),
    );
  }
});
