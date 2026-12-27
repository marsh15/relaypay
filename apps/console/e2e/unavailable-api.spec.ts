import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { expect, test } from "@playwright/test";

/** The built console (`npm run build`), started here in front of an API that knows who is signed in and nothing else. */
const build = ".next/standalone/server.js";
const environment = `env_${"a".repeat(32)}`;
let api: Server;
let server: ChildProcess;
let origin: string;

test.skip(!existsSync(build), "needs the output of npm run build");

test.beforeAll(async () => {
  const answers: Record<string, unknown> = {
    "/api/session/me": {
      userId: "u", displayName: "Operator", organisationId: "org", organisationName: "Organisation",
      organisationRole: "ORGANISATION_ADMIN", platformRole: "STANDARD", csrfToken: "t", expiresAt: null,
    },
    "/api/admin/v1/environments": [{ id: environment, name: "Test", type: "TEST", status: "ACTIVE" }],
  };
  api = createServer((request, response) => {
    const known = answers[(request.url ?? "").split("?")[0]];
    response.writeHead(known ? 200 : 503, { "Content-Type": "application/json" });
    response.end(JSON.stringify(known ?? { error: { code: "SERVICE_UNAVAILABLE", message: "Unavailable" } }));
  }).listen(0, "127.0.0.1");
  await new Promise((resolve) => api.once("listening", resolve));
  const spare = createServer().listen(0, "127.0.0.1");
  await new Promise((resolve) => spare.once("listening", resolve));
  const { port } = spare.address() as AddressInfo;
  await new Promise((resolve) => spare.close(resolve));
  origin = `http://127.0.0.1:${port}`;
  server = spawn(process.execPath, [build], {
    env: {
      ...process.env, NODE_ENV: "production", HOSTNAME: "127.0.0.1", PORT: String(port),
      INTERNAL_API_BASE_URL: `http://127.0.0.1:${(api.address() as AddressInfo).port}`,
    },
    stdio: "ignore",
  });
  await expect(async () => expect((await fetch(`${origin}/login`)).status).toBe(200)).toPass({ timeout: 60_000 });
});

test.afterAll(() => {
  server?.kill();
  api?.close();
});

for (const [name, path] of [
  ["payments", "/payments"],
  ["journals", "/ledger"],
  ["operations", "/operations?resource=payouts"],
  ["balances", "/balances"],
  ["settlement questions", "/settlement"],
  ["mismatches", "/mismatches"],
  ["the review queue", "/review"],
  ["recovery cases", "/recovery"],
  ["disputes", "/disputes"],
  ["risk reviews", "/risk"],
  ["agent runs", "/agents"],
]) {
  test(`${name} that could not be read are not shown as none`, async ({ page }) => {
    await page.goto(`${origin}${path}`);
    await expect(page.getByRole("alert").first()).toContainText("temporarily unavailable");
    await expect(page.getByRole("status").filter({ hasText: /^No |none yet/i })).toHaveCount(0);
  });
}
