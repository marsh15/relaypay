"use client";

import { useCommand } from "@/components/casework/use-command";

export function RetryRun({
  path,
  reference,
  status,
  csrfToken,
}: {
  path: string;
  reference: string;
  status: string;
  csrfToken: string;
}) {
  const { busy, send, message, answer } = useCommand(csrfToken);
  // An accepted retry removes the button; keep its confirmation on screen.
  if (status !== "FAILED" && !message) return null;

  return (
    <div className="admin-action">
      {status === "FAILED" ? (
        <button
          className="button button-secondary"
          type="button"
          disabled={busy}
          onClick={() => void send(path, {}, () => "Queued again. Reload the page to follow it.")}
        >
          {busy ? "Queuing…" : "Retry run"}
          <span className="sr-only"> {reference}</span>
        </button>
      ) : null}
      {answer}
    </div>
  );
}
