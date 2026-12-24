"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { sendCommand } from "@/lib/console-command";
import { needsRole } from "@/lib/permissions";

/** A mismatch is acknowledged, then resolved. Each step needs a note and is recorded once. */
const nextStep = {
  OPEN: { command: "acknowledge", label: "Acknowledge mismatch", field: "Acknowledgement note" },
  ACKNOWLEDGED: { command: "resolve", label: "Resolve mismatch", field: "Resolution note" },
} as const;

export function MismatchActions({
  path,
  csrfToken,
  status,
  permitted,
}: {
  path: string;
  csrfToken: string;
  status: string;
  permitted: boolean;
}) {
  const router = useRouter();
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const step = status === "OPEN" || status === "ACKNOWLEDGED" ? nextStep[status] : null;

  async function send(command: string, body: unknown, done: string) {
    setBusy(true);
    setMessage("");
    const result = await sendCommand(`${path}/${command}`, csrfToken, body);
    setBusy(false);
    setMessage(result.ok ? done : result.message);
    if (!result.ok) return;
    setNote("");
    router.refresh();
  }

  return (
    <div className="settlement-ask">
      {step ? (
        <>
          <label htmlFor="mismatch-note">{step.field}</label>
          <textarea id="mismatch-note" rows={2} maxLength={1000} value={note} onChange={(event) => setNote(event.target.value)} />
          <button
            type="button"
            className="button button-primary"
            disabled={busy || !permitted || note.trim().length === 0}
            onClick={() => void send(step.command, { note }, "Recorded. Payments and the ledger are unchanged.")}
          >
            {step.label}
          </button>
        </>
      ) : null}
      <button
        type="button"
        className="button button-secondary"
        disabled={busy || !permitted}
        onClick={() => void send("evidence-versions", {}, "A new evidence version was recorded.")}
      >
        Record current evidence
      </button>
      {permitted ? null : <p className="supporting-copy">Working on this mismatch {needsRole.administer}</p>}
      {message ? <p role="status" aria-live="polite">{message}</p> : null}
    </div>
  );
}
