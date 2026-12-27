const pages = new Set([
  "/agents", "/balances", "/disputes", "/lab", "/ledger", "/mismatches", "/operations", "/payments", "/reconcile",
  "/recovery", "/review", "/risk", "/settlement",
]);
const detail = /^\/(agents|balances|disputes|ledger|mismatches|payments|recovery|risk|settlement)\/[A-Za-z0-9_-]+$/;
const environmentId = /^env_[a-f0-9]{32}$/;

/** A query parameter as Next.js delivers it: repeated keys arrive as an array. */
export type QueryValue = string | string[] | undefined;
const consoleOrigin = "http://relaypay.test";

export function safeConsoleDestination(value: QueryValue): string {
  if (typeof value !== "string" || !value.startsWith("/") || value.startsWith("//")) return "/lab";
  const url = URL.parse(value, consoleOrigin);
  if (!url || url.origin !== consoleOrigin) return "/lab";
  if (!pages.has(url.pathname) && !detail.test(url.pathname)) return "/lab";
  return withEnvironment(url.pathname, url.searchParams.get("environment") ?? undefined);
}

export function consoleLoginPath(path: string, environment?: QueryValue): string {
  return `/login?${new URLSearchParams({ next: withEnvironment(path, environment) })}`;
}

export function isEnvironmentId(value: QueryValue): value is string {
  return typeof value === "string" && environmentId.test(value);
}

/** Carries the selected environment to another console page; a malformed one is dropped. */
export function withEnvironment(path: string, environment: QueryValue): string {
  if (!isEnvironmentId(environment)) return path;
  return `${path}?${new URLSearchParams({ environment })}`;
}
