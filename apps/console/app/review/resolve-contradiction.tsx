"use client";

import { useId, useState, type FormEvent } from "react";
import { sendCommand } from "@/lib/console-command";

/** Records what a person did about a contradicted result. The entry and the note both stay. */
export function ResolveContradiction({ path, csrfToken }: { path: string; csrfToken: string }) {
  const field = useId();
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [message, setMessage] = useState("");

  async function resolve(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const note = String(new FormData(event.currentTarget).get("note") ?? "").trim();
    if (!note) {
      setMessage("Say what was done, for example with which refund.");
      return;
    }
    setBusy(true);
    setMessage("");
    const result = await sendCommand(path, csrfToken, { note });
    setBusy(false);
    setDone(result.ok);
    setMessage(result.ok ? "Recorded as resolved. It leaves this list when the page reloads." : result.message);
  }

  return (
    <>
      {done ? null : (
        <details>
          <summary>Record what was done</summary>
          <form className="settlement-ask" onSubmit={(event) => void resolve(event)}>
            <label htmlFor={field}>What was done</label>
            <textarea id={field} name="note" rows={2} maxLength={1000} onChange={() => setMessage("")} />
            <button className="button button-secondary" type="submit" disabled={busy}>
              {busy ? "Recording…" : "Mark as resolved"}
            </button>
          </form>
        </details>
      )}
      <p role="status">{message}</p>
    </>
  );
}
