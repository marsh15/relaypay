import type { ApiError } from "@/lib/types";

export type CommandResult<T> = { ok: true; value: T } | { ok: false; message: string };

// A lost response does not mean the command was lost, so never call this a failure.
const unknownOutcome = "RelayPay did not confirm this request, and it may have been recorded.";

/** Keys of commands whose answer was lost, so that sending the same one again reuses its key. */
const unanswered = new Map<string, string>();

/**
 * Sends one operator command. Never throws, so callers always leave their busy state.
 * Set `repeatable` only for a route that honours the Idempotency-Key.
 */
export async function sendCommand<T>(
  path: string,
  csrfToken: string,
  body: unknown = {},
  { repeatable = false }: { repeatable?: boolean } = {},
): Promise<CommandResult<T>> {
  const content = JSON.stringify(body);
  const command = `${path} ${content}`;
  const key = unanswered.get(command) ?? crypto.randomUUID();
  unanswered.set(command, key);
  const unknown = {
    ok: false as const,
    message: repeatable
      ? `${unknownOutcome} Send it again unchanged: it cannot be recorded twice.`
      : `${unknownOutcome} Reload the page before trying again.`,
  };
  try {
    const response = await fetch(`/backend${path}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrfToken,
        "Idempotency-Key": key,
      },
      body: content,
    });
    const answer: unknown = await response.json();
    if (response.status < 500) unanswered.delete(command);
    if (response.ok) return { ok: true, value: answer as T };
    const message = (answer as ApiError).error?.message;
    return message ? { ok: false, message } : unknown;
  } catch {
    return unknown;
  }
}
