import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

test("administrator proves and inspects one lost capture response", async ({ page }) => {
  await page.goto("/login?next=//untrusted.example");
  await page.getByLabel("Administrator email").fill("admin@northstar.test");
  await page.getByLabel("Password").fill("RelayPay-Northstar-2026!");
  await page.getByRole("button", { name: "Sign in" }).click();

  await expect(page).toHaveURL(/\/lab$/);
  await page.getByRole("button", { name: "Run lost-response scenario" }).click();
  await expect(page.getByText("Lost-response scenario verified successfully")).toBeVisible();

  const assertions = page.getByLabel("Verified invariants");
  await expect(assertions.getByText("One provider capture effect")).toBeVisible();
  await expect(assertions.getByText("One acknowledged webhook")).toBeVisible();
  await expect(assertions.getByText("Both keys replayed identical terminal bytes")).toBeVisible();
  await expect(assertions.locator(".assertion-mismatch")).toHaveCount(0);

  await page.getByRole("link", { name: "Inspect payment evidence" }).click();
  await expect(page.getByRole("heading", { name: "Capture finalized" })).toBeVisible();
  await expect(page.getByText("Capture terminal response digests are byte-identical.")).toBeVisible();
  await expect(page.getByText("Debits equal credits")).toBeVisible();
  await expect(page.locator(".state-badge", { hasText: "DELIVERED" }).first()).toBeVisible();

  const accessibility = await new AxeBuilder({ page }).analyze();
  expect(accessibility.violations).toEqual([]);
});

test("administrator navigates every scoped operations view accessibly", async ({ page }) => {
  await page.goto("/login?next=/operations");
  await page.getByLabel("Administrator email").fill("admin@northstar.test");
  await page.getByLabel("Password").fill("RelayPay-Northstar-2026!");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/operations/);

  for (const name of [
    "Merchant accounts", "Settlements", "Beneficiaries", "Payouts", "Connectors",
    "Inbound webhooks", "Outbound webhooks", "Dead letters", "Reconciliation", "API keys",
    "Audit logs", "Usage", "Operational metrics",
  ]) {
    await page.getByRole("link", { name, exact: true }).click();
    await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
  }

  await page.setViewportSize({ width: 320, height: 900 });
  await expect(page.getByRole("heading", { name: "Operational metrics", exact: true })).toBeVisible();
  const accessibility = await new AxeBuilder({ page }).analyze();
  expect(accessibility.violations).toEqual([]);
});

test("administrator opens the dispute response queue accessibly", async ({ page }) => {
  await page.goto("/login?next=/disputes");
  await page.getByLabel("Administrator email").fill("admin@northstar.test");
  await page.getByLabel("Password").fill("RelayPay-Northstar-2026!");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/^https?:\/\/[^/]+\/disputes(?:\?.*)?$/);
  await expect(page.getByRole("heading", { name: "Dispute response" })).toBeVisible();
  await page.setViewportSize({ width: 320, height: 900 });
  const accessibility = await new AxeBuilder({ page }).analyze();
  expect(accessibility.violations).toEqual([]);
});

test("administrator inspects terminal-safe subscription recovery accessibly", async ({ page }) => {
  await page.goto("/login?next=/recovery");
  await page.getByLabel("Administrator email").fill("admin@northstar.test");
  await page.getByLabel("Password").fill("RelayPay-Northstar-2026!");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/^https?:\/\/[^/]+\/recovery(?:\?.*)?$/);
  await expect(page.getByRole("heading", { name: "Subscription recovery" })).toBeVisible();
  const caseLink = page.getByRole("table").getByRole("link").first();
  const caseId = await caseLink.textContent();
  const caseHref = await caseLink.getAttribute("href");
  expect(caseHref).toMatch(/^\/recovery\/[^?]+\?environment=env_[a-f0-9]{32}$/);
  await page.context().clearCookies();
  await page.goto(caseHref!);
  await expect(page).toHaveURL((url) => url.pathname === "/login" && url.searchParams.get("next") === caseHref);
  await page.getByLabel("Administrator email").fill("admin@northstar.test");
  await page.getByLabel("Password").fill("RelayPay-Northstar-2026!");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL((url) => url.pathname + url.search === caseHref);
  await expect(page.getByRole("heading", { name: caseId ?? "" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Scheduled actions" })).toBeVisible();
  await page.setViewportSize({ width: 320, height: 900 });
  const accessibility = await new AxeBuilder({ page }).analyze();
  expect(accessibility.violations).toEqual([]);
});
