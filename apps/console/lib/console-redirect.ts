const pages = new Set([
  "/agents", "/disputes", "/lab", "/ledger", "/operations", "/payments", "/reconcile",
  "/recovery", "/risk", "/settlement",
]);
const detail = /^\/(agents|disputes|ledger|payments|recovery|risk|settlement)\/[A-Za-z0-9_-]+$/;
const environmentId = /^env_[a-f0-9]{32}$/;
const consoleOrigin = "http://relaypay.test";

export function safeConsoleDestination(value: string | string[] | undefined): string {
  if (typeof value !== "string" || !value.startsWith("/") || value.startsWith("//")) return "/lab";
  const url = URL.parse(value, consoleOrigin);
  if (!url || url.origin !== consoleOrigin) return "/lab";
  if (!pages.has(url.pathname) && !detail.test(url.pathname)) return "/lab";
  return withEnvironment(url.pathname, url.searchParams.get("environment") ?? undefined);
}

export function consoleLoginPath(path: string, environment?: string): string {
  return `/login?${new URLSearchParams({ next: withEnvironment(path, environment) })}`;
}

function withEnvironment(path: string, environment: string | undefined): string {
  if (!environment || !environmentId.test(environment)) return path;
  return `${path}?${new URLSearchParams({ environment })}`;
}
