"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { flushSync } from "react-dom";
import { sendCommand } from "@/lib/console-command";
import { reviewReason } from "@/lib/review-reasons";

type LookupAnswer = { status: string; failureCode?: string | null; reviewReason?: string | null };

function outcomeMessage({ status, failureCode, reviewReason: reason }: LookupAnswer): string {
  if (status === "SUCCEEDED") return "The provider confirmed success. The operation left review.";
  if (status === "FAILED") {
    return `The provider confirmed a failure${failureCode ? ` (${failureCode})` : ""}. The operation left review.`;
  }
  return `Still in review: ${reviewReason(reason).label.toLowerCase()}.`;
}

/** `refresh` reloads the page's evidence afterwards; a list that would drop the row turns it off. */
export function RetryLookupButton({
  operationId,
  status,
  csrfToken,
  refresh = true,
}: {
  operationId: string;
  status: string;
  csrfToken: string;
  refresh?: boolean;
}) {
  const router = useRouter();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const openerRef = useRef<HTMLButtonElement>(null);
  const messageRef = useRef<HTMLParagraphElement>(null);
  const [busy, setBusy] = useState(false);
  const [settled, setSettled] = useState(false);
  const [message, setMessage] = useState("");
  const reviewable = status === "REQUIRES_REVIEW" && !settled;
  // A lookup that settles the operation removes the button; keep its confirmation on screen.
  if (!reviewable && !message) return null;

  async function retry() {
    setBusy(true);
    setMessage("");
    const result = await sendCommand<LookupAnswer>(
      `/api/v1/operations/${operationId}/retry_lookup`,
      csrfToken,
    );
    dialogRef.current?.close();
    flushSync(() => {
      setBusy(false);
      setMessage(result.ok ? outcomeMessage(result.value) : result.message);
      setSettled(result.ok && result.value.status !== "REQUIRES_REVIEW");
    });
    (openerRef.current ?? messageRef.current)?.focus();
    if (result.ok && refresh) router.refresh();
  }

  return (
    <div className="admin-action">
      {reviewable ? (
        <button ref={openerRef} className="button button-secondary" type="button" onClick={() => dialogRef.current?.showModal()}>
          Retry status lookup
        </button>
      ) : null}
      <p ref={messageRef} role="status" tabIndex={-1}>{message}</p>
      <dialog
        ref={dialogRef}
        aria-labelledby={`lookup-title-${operationId}`}
        onCancel={(event) => {
          if (busy) event.preventDefault();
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
