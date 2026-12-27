"use client";

import { useState } from "react";
import { useCommand } from "@/components/casework/use-command";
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
  const { busy, send, answer } = useCommand(csrfToken);
  const [note, setNote] = useState("");
  const step = status === "OPEN" || status === "ACKNOWLEDGED" ? nextStep[status] : null;

  async function record(command: string, body: unknown, done: string) {
    if (await send(`${path}/${command}`, body, () => done)) setNote("");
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
            onClick={() => void record(step.command, { note }, "Recorded. Payments and the ledger are unchanged.")}
          >
            {step.label}
          </button>
        </>
      ) : null}
      <button
        type="button"
        className="button button-secondary"
        disabled={busy || !permitted}
        onClick={() => void record("evidence-versions", {}, "A new evidence version was recorded.")}
      >
        Record current evidence
      </button>
      {permitted ? null : <p className="supporting-copy">Working on this mismatch {needsRole.operate}</p>}
      {answer}
    </div>
  );
}
