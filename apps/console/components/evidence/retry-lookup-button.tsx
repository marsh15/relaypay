"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { sendCommand } from "@/lib/console-command";

export function RetryLookupButton({
  operationId,
  status,
  csrfToken,
}: {
  operationId: string;
  status: string;
  csrfToken: string;
}) {
  const router = useRouter();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const openerRef = useRef<HTMLButtonElement>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const reviewable = status === "REQUIRES_REVIEW";
  // A lookup that settles the operation removes the button; keep its confirmation on screen.
  if (!reviewable && !message) return null;

  async function retry() {
    setBusy(true);
    setMessage(null);
    const result = await sendCommand(`/api/v1/operations/${operationId}/retry_lookup`, csrfToken);
    setMessage(result.ok ? "Status lookup requested. Mutation was not resent." : result.message);
    setBusy(false);
    dialogRef.current?.close();
    openerRef.current?.focus();
    if (result.ok) router.refresh();
  }

  return (
    <div className="admin-action">
      {reviewable ? (
        <button ref={openerRef} className="button button-secondary" type="button" onClick={() => dialogRef.current?.showModal()}>
          Retry status lookup
        </button>
      ) : null}
      {message ? <p role="status">{message}</p> : null}
      <dialog
        ref={dialogRef}
        aria-labelledby={`lookup-title-${operationId}`}
        onCancel={(event) => {
          if (busy) event.preventDefault();
          else openerRef.current?.focus();
        }}
      >
        <div className="dialog-content">
          <h3 id={`lookup-title-${operationId}`}>Query provider status?</h3>
          <p>This action performs a status-only lookup using the stable key. It never repeats the provider mutation.</p>
          <div className="dialog-actions">
            <button className="button button-secondary" type="button" disabled={busy} onClick={() => dialogRef.current?.close()}>
              Cancel
            </button>
            <button className="button button-primary" type="button" disabled={busy} onClick={retry}>
              {busy ? "Querying…" : "Confirm lookup"}
            </button>
          </div>
        </div>
      </dialog>
    </div>
  );
}
