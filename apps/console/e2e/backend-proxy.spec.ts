import { expect, test } from "@playwright/test";
import { NextRequest } from "next/server";

import { GET, POST } from "@/app/backend/[...path]/route";

test("console proxy keeps internal endpoints private", async () => {
  const path = ["metrics"];
  const response = await GET(new NextRequest("http://console.test/backend/metrics"), {
    params: Promise.resolve({ path }),
  });

  expect(response.status).toBe(404);
  expect(response.headers.get("cache-control")).toBe("no-store");
});

test("console proxy keeps the package download filename", async () => {
  const originalFetch = globalThis.fetch;
  const target = "api/admin/v1/environments/env_1/dispute-packages/dpp_1/download";
  globalThis.fetch = async () =>
    new Response("zip", {
      headers: { "Content-Disposition": 'attachment; filename="dpp_1.zip"' },
    });
  try {
    const response = await GET(new NextRequest(`http://console.test/backend/${target}`), {
      params: Promise.resolve({ path: target.split("/") }),
    });
    expect(response.headers.get("content-disposition")).toBe('attachment; filename="dpp_1.zip"');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("console proxy preserves an empty successful connector response", async () => {
  const originalFetch = globalThis.fetch;
  const target = "api/admin/v1/environments/env_1/connector-versions/ver_1/activate";
  const path = target.split("/");
  const request = new NextRequest(`http://console.test/backend/${target}`, {
    method: "POST",
    headers: { cookie: "relaypay_session=example", "x-csrf-token": "example" },
  });
  globalThis.fetch = async (url, init) => {
    expect(String(url)).toMatch(new RegExp(`/${target}$`));
    expect(new Headers(init?.headers).get("x-csrf-token")).toBe("example");
    return new Response(null, { status: 204 });
  };
  try {
    const response = await POST(request, { params: Promise.resolve({ path }) });
    expect(response.status).toBe(204);
    expect(response.body).toBeNull();
  } finally {
    globalThis.fetch = originalFetch;
  }
});
