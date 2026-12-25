import type { ApiError } from "@/lib/types";

/** `refusal` is what the API said when it refused; without it the outcome is unknown or nothing was sent. */
export type CommandResult<T> =
  | { ok: true; value: T; status: number }
  | { ok: false; message: string; refusal?: ApiError["error"] };

// A lost response does not mean the command was lost, so never call this a failure.
const unknownOutcome = "RelayPay did not confirm this request, and it may have been recorded.";

const signedOut =
  "Your session has ended, so nothing was sent. Sign in again in another tab, then repeat this here: what you typed is kept.";

/** Keys of commands whose answer was lost, so that sending the same one again reuses its key. */
const unanswered = new Map<string, string>();

/**
 * Sends one operator command. Never throws, so callers always leave their busy state.
 * Set `repeatable` only for a route that recognises a repeat, by the Idempotency-Key or a reference in the body.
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
    if (response.ok) return { ok: true, value: answer as T, status: response.status };
    if (response.status === 401) return { ok: false, message: signedOut };
    const refusal = (answer as ApiError).error;
    return refusal?.message ? { ok: false, message: refusal.message, refusal } : unknown;
  } catch {
    return unknown;
  }
}
