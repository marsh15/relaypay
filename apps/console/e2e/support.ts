import { expect, type APIRequestContext, type APIResponse, type Browser, type Cookie, type Page } from "@playwright/test";

type Json = Record<string, unknown>;

export type Operator = {
  cookies: Cookie[];
  environment: string;
  /** The TEST environment's admin routes, through the console's own proxy. */
  base: string;
  headers: Record<string, string>;
};

export async function answer(response: Promise<APIResponse>): Promise<Json> {
  const settled = await response;
  expect(settled.ok(), await settled.text()).toBe(true);
  return (await settled.json()) as Json;
}

/** Signs in on the login page that is open. Repeated like `signIn`, which is for journeys that start elsewhere. */
export async function submitSignIn(page: Page): Promise<void> {
  await expect(async () => {
    await page.getByLabel("Email").fill("admin@northstar.test");
    await page.getByLabel("Password").fill("RelayPay-Northstar-2026!");
    const answered = page.waitForResponse("**/backend/api/session/login");
    await page.getByRole("button", { name: "Sign in" }).click();
    expect((await answered).status()).toBe(200);
  }).toPass({ intervals: [15_000], timeout: 120_000 });
}

/** One sign-in for a whole file, retried: the API allows ten a minute and every journey needs one. */
export async function signIn(browser: Browser, email = "admin@northstar.test"): Promise<Operator> {
  const context = await browser.newContext();
  await expect(async () => {
    const response = await context.request.post("/backend/api/session/login", {
      data: { email, password: "RelayPay-Northstar-2026!" },
    });
    expect(response.status()).toBe(200);
  }).toPass({ intervals: [15_000], timeout: 120_000 });
  const me = await answer(context.request.get("/backend/api/session/me"));
  const listed = await context.request.get("/backend/api/admin/v1/environments");
  const environments = (await listed.json()) as Array<{ id: string; type: string }>;
  const environment = environments.find((item) => item.type === "TEST")?.id ?? "";
  const cookies = await context.cookies();
  await context.close();
  return {
    cookies,
    environment,
    base: `/backend/api/admin/v1/environments/${environment}`,
    headers: { "X-CSRF-Token": String(me.csrfToken) },
  };
}

/** Tells the provider simulator how to misbehave. */
export async function provider(request: APIRequestContext, control: "chaos" | "faults", data: object) {
  const response = await request.post(`http://localhost:8001/control/${control}`, {
    headers: { "X-Provider-Control": process.env.PROVIDER_CONTROL_SECRET ?? "dev-provider-control-secret-change-me" },
    data: { accountId: "acct_relaypay_demo", ...data },
  });
  expect(response.ok(), await response.text()).toBe(true);
}

/** A merchant's own requests, sent with an API key made for this run. */
export class Merchant {
  private constructor(
    private readonly request: APIRequestContext,
    private readonly secret: string,
    private readonly customer: string,
  ) {}

  static async create(request: APIRequestContext, operator: Operator): Promise<Merchant> {
    const key = await answer(
      request.post(`${operator.base}/api-keys`, {
        headers: operator.headers,
        data: { name: "Console journeys", scopes: ["customers:write", "payments:read", "payments:write"] },
      }),
    );
    const merchant = new Merchant(request, String(key.secret), "");
    const customer = await merchant.post("/v1/customers", {
      merchant_customer_reference: `journey-${crypto.randomUUID()}`,
    });
    return new Merchant(request, String(key.secret), String(customer.id));
  }

  async post(path: string, data: Json = {}): Promise<Json> {
    return answer(
      this.request.post(`http://localhost:8000/api${path}`, {
        headers: { Authorization: `Bearer ${this.secret}`, "Idempotency-Key": crypto.randomUUID() },
        data,
      }),
    );
  }

  /** An authorised payment, ready to be captured. */
  async authorised(amount: number, reference = `journey-${crypto.randomUUID()}`): Promise<string> {
    const payment = await this.post("/v1/payment_intents", {
      customer_id: this.customer, merchant_reference: reference, amount,
    });
    await this.post(`/v2/payment_intents/${String(payment.id)}/authorize`);
    return String(payment.id);
  }

  /** Captures all of it, or part. */
  async capture(payment: string, amount?: number): Promise<Json> {
    return this.post(`/v2/payment_intents/${payment}/capture`, amount ? { amount } : {});
  }

  /** The provider simulator misbehaves until `provider(request, "chaos", { enabled: false })`. */
  async captureWithoutAnAnswer(payment: string): Promise<void> {
    // Without its webhook, one unreadable answer leaves the capture for a person to look up.
    await provider(this.request, "chaos", { webhookDropBps: 10_000 });
    await provider(this.request, "faults", { stableKey: `capture:${payment}`, faultType: "MALFORMED" });
    await this.capture(payment);
  }
}
