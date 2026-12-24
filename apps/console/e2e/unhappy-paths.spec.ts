import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Cookie, type Page } from "@playwright/test";

const credentials = { email: "admin@northstar.test", password: "RelayPay-Northstar-2026!" };
let session: Cookie[] = [];

// One sign-in for the whole file: the API allows ten a minute and the other journeys use them.
test.beforeAll(async ({ browser }) => {
  test.setTimeout(150_000);
  const context = await browser.newContext();
  await expect(async () => {
    const response = await context.request.post("/backend/api/session/login", { data: credentials });
    expect(response.status()).toBe(200);
  }).toPass({ intervals: [15_000], timeout: 120_000 });
  session = await context.cookies();
  await context.close();
});

async function open(page: Page, path: string) {
  await page.context().addCookies(session);
  await page.goto(path);
}

const unconfirmed = /did not confirm this request, and it may have been recorded/;

test("the selected environment follows the operator through the console", async ({ page }) => {
  await open(page, "/payments");
  const option = page.getByLabel("Environment").locator("option", { hasText: "LIVE LIKE" }).first();
  const live = (await option.getAttribute("value")) ?? "";
  expect(live).toMatch(/^env_[0-9a-f]{32}$/);
  await page.getByLabel("Environment").selectOption(live);
  await page.getByRole("button", { name: "Apply scope" }).click();
  await expect(page).toHaveURL((url) => url.searchParams.get("environment") === live);

  for (const [name, path] of [
    ["Ledger", "/ledger"], ["Reconcile", "/reconcile"], ["Recovery", "/recovery"],
    ["Disputes", "/disputes"], ["Risk", "/risk"], ["Agents", "/agents"],
  ]) {
    await page.getByRole("navigation").getByRole("link", { name, exact: true }).click();
    await expect(page).toHaveURL((url) => url.pathname === path && url.searchParams.get("environment") === live);
  }
  await expect(page.getByLabel("Environment")).toHaveValue(live);

  await page.getByLabel("Open record by ID").getByRole("textbox").fill(`pay_${"0".repeat(32)}`);
  await page.getByRole("button", { name: "Open", exact: true }).click();
  await expect(page).toHaveURL(`/payments/pay_${"0".repeat(32)}?environment=${live}`);
  await expect(page.getByRole("heading", { name: "Resource not found" })).toBeVisible();

  await page.context().clearCookies();
  await page.goto(`/disputes?environment=${live}`);
  await expect(page).toHaveURL(
    (url) => url.pathname === "/login" && url.searchParams.get("next") === `/disputes?environment=${live}`,
  );
});

test("an unknown environment is reported instead of replaced", async ({ page }) => {
  await open(page, "/payments");
  for (const path of ["agents", "disputes", "ledger", "operations", "payments", "recovery", "risk", "settlement"]) {
    await page.goto(`/${path}?environment=env_${"0".repeat(32)}`);
    await expect(page.getByRole("heading", { name: "Resource not found" })).toBeVisible();
  }
});

test("an interrupted scenario shows its error code, not failed assertions", async ({ page }) => {
  await open(page, "/lab");
  await page.route("**/backend/api/demo/scenarios", (route) =>
    route.fulfill({
      status: 201,
      json: {
        scenario_run_id: "scn_1", status: "NEEDS_INSPECTION", correlation_id: "scenario:scn_1",
        payment_intent_id: null, steps: [{ key: "setup", label: "Setup", status: "RUNNING" }],
        assertions: {}, safe_error_code: "SCENARIO_EXECUTION_ERROR",
      },
    }),
  );
  await page.getByRole("button", { name: "Run lost-response scenario" }).click();
  await expect(page.getByText("SCENARIO_EXECUTION_ERROR")).toBeVisible();
  await expect(page.getByText("Setup (not completed)")).toBeVisible();
  await expect(page.locator(".assertion-row")).toHaveCount(0);
  await expect(page.getByText("undefined")).toHaveCount(0);
  const accessibility = await new AxeBuilder({ page }).analyze();
  expect(accessibility.violations).toEqual([]);
});

test("a lost command response frees the form and keeps what was typed", async ({ page }) => {
  await open(page, "/settlement");
  await page.route("**/backend/api/admin/v1/environments/*/settlement-questions", (route) => route.abort());
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByText(unconfirmed)).toBeVisible();
  await expect(page.getByRole("button", { name: "Ask", exact: true })).toBeEnabled();

  await page.getByRole("navigation").getByRole("link", { name: "Risk", exact: true }).click();
  await page.getByRole("button", { name: "Run risk review" }).click();
  await expect(page).toHaveURL(/\/risk\/rsk_[0-9a-f]{32}/);
  await page.route("**/annotations", (route) =>
    route.fulfill({ status: 409, json: { error: { code: "SYNTHETIC", message: "Synthetic refusal" } } }),
  );
  await page.getByLabel("Annotation").fill("Keep this note.");
  await page.getByRole("button", { name: "Add annotation" }).click();
  await expect(page.getByText("Synthetic refusal")).toBeVisible();
  await expect(page.getByLabel("Annotation")).toHaveValue("Keep this note.");
});

test("one replay confirmation sends one request and shows the refusal", async ({ page }) => {
  await open(page, "/lab");
  await page.getByRole("button", { name: "Run lost-response scenario" }).click();
  await page.getByRole("link", { name: "Inspect payment evidence" }).click();
  let requests = 0;
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/replay", async (route) => {
    requests += 1;
    await held;
    await route.fulfill({
      status: 409,
      json: { error: { code: "DELIVERY_NOT_TERMINAL", message: "Only a terminal webhook delivery can be replayed" } },
    });
  });
  await page.getByRole("button", { name: "Replay delivery" }).first().click();
  await page.getByRole("button", { name: "Confirm replay" }).dblclick();
  await expect(page.getByRole("button", { name: "Scheduling…" })).toBeDisabled();
  release();
  await expect(page.getByText("Only a terminal webhook delivery can be replayed")).toBeVisible();
  expect(requests).toBe(1);
});

test("a member of several organisations can name the one to sign in to", async ({ page }) => {
  const organisationId = `org_${"b".repeat(32)}`;
  const bodies: Array<Record<string, unknown>> = [];
  await page.route("**/backend/api/session/login", (route) => {
    bodies.push(route.request().postDataJSON());
    return route.fulfill({
      status: 409,
      json: { error: { code: "ORGANISATION_CONTEXT_REQUIRED", message: "Select exactly one organisation context" } },
    });
  });
  await page.goto("/login");
  await page.getByLabel("Administrator email").fill(credentials.email);
  await page.getByLabel("Password").fill(credentials.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByLabel("Organisation ID").fill(organisationId);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText("This account has no active membership in that organisation.")).toBeVisible();
  expect(bodies.map((body) => body.organisationId)).toEqual([undefined, organisationId]);
  const accessibility = await new AxeBuilder({ page }).analyze();
  expect(accessibility.violations).toEqual([]);
});
