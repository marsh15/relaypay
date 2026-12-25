"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { sendCommand } from "@/lib/console-command";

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
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  // An accepted retry removes the button; keep its confirmation on screen.
  if (status !== "FAILED" && !message) return null;

  async function retry() {
    setBusy(true);
    setMessage("");
    const result = await sendCommand(path, csrfToken);
    setBusy(false);
    setMessage(result.ok ? "Queued again. Reload the page to follow it." : result.message);
    if (result.ok) router.refresh();
  }

  return (
    <div className="admin-action">
      {status === "FAILED" ? (
        <button className="button button-secondary" type="button" disabled={busy} onClick={() => void retry()}>
          {busy ? "Queuing…" : "Retry run"}
          <span className="sr-only"> {reference}</span>
        </button>
      ) : null}
      <p role="status">{message}</p>
    </div>
  );
}
