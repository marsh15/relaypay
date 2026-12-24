import type { ApiError } from "@/lib/types";

export type CommandResult<T> = { ok: true; value: T } | { ok: false; message: string };

// A lost response does not mean the command was lost, so never call this a failure.
const unknownOutcome =
  "RelayPay did not confirm this request, and it may have been recorded. Reload the page before trying again.";

/** Sends one operator command. Never throws, so callers always leave their busy state. */
export async function sendCommand<T>(
  path: string,
  csrfToken: string,
  body: unknown = {},
): Promise<CommandResult<T>> {
  try {
    const response = await fetch(`/backend${path}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrfToken,
        "Idempotency-Key": crypto.randomUUID(),
      },
      body: JSON.stringify(body),
    });
    if (response.ok) return { ok: true, value: (await response.json()) as T };
    const payload = (await response.json()) as ApiError;
    return { ok: false, message: payload.error?.message ?? unknownOutcome };
  } catch {
    return { ok: false, message: unknownOutcome };
  }
}
