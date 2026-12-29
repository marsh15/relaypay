import { createHash } from "node:crypto";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { answer, Merchant, signIn, type Operator } from "./support";

let admin: Operator;
let analyst: Operator;
let approver: Operator;
let viewer: Operator;

test.beforeAll(async ({ browser }) => {
  test.setTimeout(500_000);
  admin = await signIn(browser);
  analyst = await signIn(browser, "analyst@northstar.test");
  approver = await signIn(browser, "approver@northstar.test");
  viewer = await signIn(browser, "viewer@northstar.test");
});

/** Whatever the page does next, this person does. */
async function actAs(page: Page, person: Operator): Promise<void> {
  await page.context().clearCookies();
  await page.context().addCookies(person.cookies);
}

async function expectAccessible(page: Page): Promise<void> {
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
}

async function capturedPayment(page: Page, amount: number): Promise<string> {
  await actAs(page, admin);
  const merchant = await Merchant.create(page.request, admin);
  const payment = await merchant.authorised(amount);
  await merchant.capture(payment);
  return payment;
}

/** A dispute nobody has worked on, without any evidence. */
async function openDispute(page: Page): Promise<string> {
  const payment = await capturedPayment(page, 5_000);
  const dispute = await answer(
    page.request.post(`${admin.base}/disputes`, {
      headers: admin.headers,
      data: {
        paymentIntentId: payment, networkDisputeId: `E2E-${crypto.randomUUID()}`, reasonCode: "FRAUD",
        amount: 5_000, dueAt: new Date(Date.now() + 7 * 86_400_000).toISOString(), evidence: {},
      },
    }),
  );
  return String(dispute.id);
}

/** The recovery that follows a declined subscription charge. */
async function openRecovery(page: Page): Promise<string> {
  await actAs(page, admin);
  const { base, headers } = admin;
  const key = crypto.randomUUID();
  const listed = await page.request.get(`${base}/subscriptions`);
  const subscription = ((await listed.json()) as Array<{ id: string }>)[0]?.id;
  const invoice = await answer(
    page.request.post(`${base}/subscriptions/${subscription}/invoices`, {
      headers, data: { externalId: `inv-${key}`, dueAt: new Date().toISOString() },
    }),
  );
  const failure = await answer(
    page.request.post(`${base}/subscription-invoices/${String(invoice.id)}/failures`, {
      headers: { ...headers, "Idempotency-Key": key },
      data: {
        subscriptionId: subscription, providerAttemptId: `attempt-${key}`,
        providerCode: "INSUFFICIENT_FUNDS", outcome: "VERIFIED_FAILED", evidence: { source: "e2e" },
      },
    }),
  );
  return String(failure.caseId);
}

/** Each site is reviewed once, so this opens the review it already has. Only a person ends its escalation. */
async function escalatedReview(page: Page, person: Operator): Promise<string> {
  const review = await answer(
    page.request.post(`${person.base}/risk-reviews`, { headers: person.headers, data: { siteRef: "SUSPICIOUS_CLAIMS" } }),
  );
  return String(review.id);
}

test("a dispute is recorded, drafted, approved by a second person and submitted", async ({ page }) => {
  const payment = await capturedPayment(page, 20_001);
  const reference = `E2E-${crypto.randomUUID()}`;
  const note = `Delivery checked for ${reference}`;

  await actAs(page, analyst);
  await page.goto(`/disputes?environment=${analyst.environment}&payment=${payment}`);
  await expect(page.getByLabel("Payment ID")).toHaveValue(payment);
  await page.getByLabel("Network reference").fill(reference);
  await page.getByLabel("Reason", { exact: true }).selectOption("PRODUCT_NOT_RECEIVED");
  await page.getByLabel("Answer by (UTC)").fill(new Date(Date.now() + 86_400_000).toISOString().slice(0, 16));
  await page.getByLabel("Delivery status (optional)").fill("Delivered on 12 December");

  // A refusal lands on its field and takes nothing away.
  const amount = page.getByLabel("Disputed amount (₹)");
  await amount.fill("200.02");
  await page.getByRole("button", { name: "Record dispute" }).click();
  await expect(amount).toHaveAccessibleDescription(/This payment captured ₹200\.01\./);
  await expect(amount).toBeFocused();
  await expect(page.getByLabel("Network reference")).toHaveValue(reference);
  await expect(page.getByLabel("Delivery status (optional)")).toHaveValue("Delivered on 12 December");
  await expectAccessible(page);
  await amount.fill("200.01");
  await page.getByRole("button", { name: "Record dispute" }).click();

  await expect(page).toHaveURL(/\/disputes\/dpc_[0-9a-f]{32}\?environment=/);
  const dispute = page.url();
  const claim = page.getByRole("region", { name: "What is disputed" });
  const reply = page.getByRole("region", { name: "Reply to the network" });
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(reference);
  await expect(claim).toContainText("₹200.01 of ₹200.01 ordered");
  await expect(claim).toContainText("Delivered on 12 December");
  await expect(claim.getByText("Missing", { exact: true })).toHaveCount(1);

  await page.getByRole("link", { name: "← Disputes" }).click();
  await expect(page.getByRole("row", { name: reference })).toContainText(/Due in (1 day|23 hours)/);
  const desktop = page.viewportSize();
  await page.setViewportSize({ width: 320, height: 900 });
  await expectAccessible(page);
  await page.setViewportSize(desktop!);
  await page.getByRole("link", { name: reference }).click();

  await page.getByRole("button", { name: "Draft the reply" }).click();
  await expect(page.getByLabel("Reply text")).toHaveValue(/delivery status/);
  await expect(reply).toContainText("This reply goes out without the delivery proof.");
  await page.getByRole("button", { name: "Freeze for approval" }).click();
  await expect(reply).toContainText("You prepared package 1, so someone else has to approve or reject it.");
  await expect(page.getByRole("button", { name: /^(Approve|Reject)/ })).toHaveCount(0);

  // The approver reads the reply, can check the file against its digest, and sees none of the maker's controls.
  await actAs(page, approver);
  await page.goto(dispute);
  await expect(reply).toContainText("This reply goes out without the delivery proof.");
  await expect(reply.getByRole("blockquote")).toContainText("delivery status");
  const file = await reply.getByRole("link", { name: "Download the ZIP" }).getAttribute("href");
  const downloaded = await page.request.get(file ?? "");
  expect(downloaded.ok()).toBe(true);
  await expect(reply).toContainText(createHash("sha256").update(await downloaded.body()).digest("hex"));
  await expect(page.getByRole("main").getByRole("button")).toHaveText(["Approve package 1", "Reject package 1"]);
  await expectAccessible(page);
  await page.getByLabel("Note on your decision (optional)").fill(note);
  await page.getByRole("button", { name: "Approve package 1" }).click();
  await expect(reply).toContainText("The reply in package 1 is approved, but the network does not have it yet.");

  await actAs(page, analyst);
  await page.goto(dispute);
  await page.getByRole("button", { name: "Submit to the network" }).click();
  const question = page.getByRole("dialog", { name: "Submit package 1 to the network?" });
  await expect(question).toContainText("The network gets this reply once.");
  await expectAccessible(page);
  await question.getByRole("button", { name: "Submit now" }).click();
  await expect(reply).toContainText("The network has the reply in package 1.");
  await expect(reply).toContainText("Prepared byNorthstar Demo operations analyst");
  await expect(reply).toContainText("Approved byNorthstar Demo approver");
  await expect(reply).toContainText(note);
  await page.setViewportSize({ width: 320, height: 900 });
  await expectAccessible(page);
});

test("a rejected reply goes back to the analyst with the reason", async ({ page }) => {
  const dispute = await openDispute(page);
  const path = `/disputes/${dispute}?environment=${analyst.environment}`;
  const reply = page.getByRole("region", { name: "Reply to the network" });
  await actAs(page, analyst);
  for (const step of ["agent-drafts", "packages"]) {
    await answer(page.request.post(`${analyst.base}/disputes/${dispute}/${step}`, { headers: analyst.headers, data: {} }));
  }

  await actAs(page, approver);
  await page.goto(path);
  await page.getByLabel("Note on your decision (optional)").fill("Say how the customer signed in");
  await page.getByRole("button", { name: "Reject package 1" }).click();
  await expect(reply).toContainText("The reply in package 1 was rejected. Changing it needs an operations analyst");

  await actAs(page, analyst);
  await page.goto(path);
  await expect(reply).toContainText("Northstar Demo approver wrote: “Say how the customer signed in”");
  await page.getByLabel("Reply text").fill("The customer signed in with a one-time code.");
  await page.getByRole("button", { name: "Save as draft 2" }).click();
  await page.getByRole("button", { name: "Freeze for approval" }).click();
  await expect(reply).toContainText("You prepared package 2, so someone else has to approve or reject it.");
  const earlier = page.getByRole("region", { name: "Earlier packages" });
  await expect(earlier.getByRole("row", { name: /^1 / })).toContainText("Say how the customer signed in");
});

test("stopping a recovery asks first, and cancelling changes nothing", async ({ page }) => {
  const recovery = await openRecovery(page);
  const scheduled = async () => {
    const item = await answer(page.request.get(`${admin.base}/recovery-cases/${recovery}`));
    return (item.actions as Array<{ status: string }>).filter(({ status }) => status === "SCHEDULED").length;
  };
  await page.goto(`/recovery/${recovery}?environment=${admin.environment}`);
  const stop = page.getByRole("button", { name: "Stop recovery of this invoice" });
  const question = page.getByRole("dialog", { name: /^Stop contacting and charging .+ for this invoice\?$/ });

  await stop.click();
  // RelayPay may have sent the first message already, so only the charges are certain.
  await expect(question).toContainText(/Cancels \d messages? and 3 payment retries\. It cannot be undone\./);
  await expectAccessible(page);
  await question.getByRole("button", { name: "Cancel" }).click();
  await expect(question).toBeHidden();
  await expect(stop).toBeFocused();
  await page.reload();
  await expect(stop).toBeVisible();
  expect(await scheduled()).toBeGreaterThanOrEqual(3);

  await stop.click();
  await question.getByRole("button", { name: "Stop recovery" }).click();
  await expect(page.getByText(/^Recovery has ended: the customer opted out/)).toBeVisible();
  await expect(stop).toHaveCount(0);
  expect(await scheduled()).toBe(0);
});

test("a risk annotation stays with its author, and a decision sends its own reason", async ({ page }) => {
  await actAs(page, analyst);
  const review = await escalatedReview(page, analyst);
  const note = `Asked the owner about the claim ${crypto.randomUUID()}`;
  await page.goto(`/risk/${review}?environment=${analyst.environment}`);
  await page.getByLabel("Annotation").fill(note);
  await page.getByRole("button", { name: "Add annotation" }).click();
  const annotation = page.getByRole("listitem").filter({ hasText: note });
  await expect(annotation).toContainText("Northstar Demo operations analyst");
  await page.reload();
  await expect(annotation).toContainText("Northstar Demo operations analyst");

  // A real decision would end the only escalation of this site, so the API's answer is a stand-in.
  let sent: unknown = null;
  await page.route("**/escalation/disposition", (route) => {
    sent = route.request().postDataJSON();
    return route.fulfill({ status: 409, json: { error: { code: "CONFLICT", message: "Somebody else has decided this" } } });
  });
  await actAs(page, approver);
  await page.reload();
  await page.getByRole("button", { name: "Record decision" }).click();
  await expect(page.getByLabel("Decision", { exact: true })).toHaveAccessibleDescription("Choose a decision.");
  await expect(page.getByLabel("Reason for the decision")).toHaveAccessibleDescription(/not recorded without one/);
  await expectAccessible(page);
  expect(sent).toBeNull();
  await page.getByLabel("Decision", { exact: true }).selectOption("Ask the merchant for documents");
  await page.getByLabel("Reason for the decision").fill("The claim needs a source");
  await page.getByRole("button", { name: "Record decision" }).click();
  await expect(page.getByText("Somebody else has decided this")).toBeVisible();
  await expect(page.getByLabel("Reason for the decision")).toHaveValue("The claim needs a source");
  expect(sent).toEqual({ disposition: "REQUEST_DOCUMENTS", note: "The claim needs a source" });
});

test("a run leads to what it worked for", async ({ page }) => {
  const dispute = await openDispute(page);
  const recovery = await openRecovery(page);
  // The same question asked again has no run of its own, so this one is unlike any other.
  const question = await answer(
    page.request.post(`${admin.base}/settlement-questions`, {
      headers: { ...admin.headers, "Idempotency-Key": crypto.randomUUID() },
      data: { question: `What is journey ${crypto.randomUUID()}?` },
    }),
  );
  // Newest first, so each of these is the first run of its kind.
  for (const [run, source, path] of [
    ["Answer a dispute", "Dispute case", `/disputes/${dispute}`],
    ["Recover a declined subscription charge", "Recovery case", `/recovery/${recovery}`],
    ["Answer a settlement question", "Settlement question", `/settlement/${String(question.id)}`],
  ] as const) {
    await page.goto(`/agents?environment=${admin.environment}`);
    await page.getByRole("link", { name: run }).first().click();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(run);
    await expectAccessible(page);
    await page.getByRole("link", { name: source }).first().click();
    await expect(page).toHaveURL(`${path}?environment=${admin.environment}`);
  }
});

test("a viewer reads every case and is told who can act", async ({ page }) => {
  const dispute = await openDispute(page);
  const recovery = await openRecovery(page);
  const review = await escalatedReview(page, admin);
  await actAs(page, viewer);
  await page.goto(`/disputes?environment=${viewer.environment}`);
  await expect(
    page.getByText("Recording a dispute needs an operations analyst or organisation administrator."),
  ).toBeVisible();
  await expect(page.getByText("Record a dispute", { exact: true })).toHaveCount(0);
  for (const [path, sentence] of [
    [`/disputes/${dispute}`, "There is no draft yet. Writing one needs an operations analyst"],
    [`/recovery/${recovery}`, "Stopping recovery needs an operations analyst"],
    [`/risk/${review}`, "Adding one needs an operations analyst"],
  ] as const) {
    await page.goto(`${path}?environment=${viewer.environment}`);
    await expect(page.getByText(sentence)).toBeVisible();
    await expect(page.getByRole("main").getByRole("button")).toHaveCount(0);
    await expectAccessible(page);
  }
});
