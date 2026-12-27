import "server-only";

import { notFound, redirect } from "next/navigation";
import { consoleLoginPath, isEnvironmentId, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { backendFetch, getSession } from "@/lib/server-api";
import type { Environment, Session } from "@/lib/types";

export async function requireSession(path: string, environment?: QueryValue): Promise<Session> {
  const session = await getSession();
  if (!session) redirect(consoleLoginPath(path, environment));
  return session;
}

/**
 * The environment that holds a record. A link without one, typed from an id, is completed: each of the
 * organisation's environments is asked in turn, and the page opens under the one that has it.
 */
export async function locateEnvironment(
  requested: QueryValue,
  path: string,
  apiPath: (environmentId: string) => string,
): Promise<string> {
  if (requested) return requireEnvironmentId(requested);
  const login = consoleLoginPath(path);
  for (const { id } of await readRecord<Environment[]>("/api/admin/v1/environments", login)) {
    const response = await backendFetch(apiPath(id));
    if (response.ok) redirect(withEnvironment(path, id));
  }
  notFound();
}

/** The environment a detail page needs. Checked before it is placed in a backend path. */
export function requireEnvironmentId(environment: QueryValue): string {
  if (!isEnvironmentId(environment)) notFound();
  return environment;
}

/** One list, or null when the API could not answer: the page must say so, not show it empty. */
export async function readList<T>(apiPath: string, loginPath: string): Promise<T | null> {
  const response = await backendFetch(apiPath);
  if (response.status === 401) redirect(loginPath);
  if (response.status === 404) notFound();
  return response.ok ? ((await response.json()) as T) : null;
}

/** One record. Any answer other than "found" or "not found" reaches the error page. */
export async function readRecord<T>(apiPath: string, loginPath: string): Promise<T> {
  const record = await readList<T>(apiPath, loginPath);
  if (record === null) throw new Error("This evidence is temporarily unavailable.");
  return record;
}

/** The first environment when none is requested; an unknown one is not found, never replaced. */
export async function selectEnvironment(
  requested: QueryValue,
  loginPath: string,
): Promise<{ environments: Environment[]; environment: Environment | undefined }> {
  const environments = await readRecord<Environment[]>("/api/admin/v1/environments", loginPath);
  if (!requested) return { environments, environment: environments[0] };
  const environment = environments.find((item) => item.id === requested);
  if (!environment) notFound();
  return { environments, environment };
}
