"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { sendCommand } from "@/lib/console-command";

export function ReplayDeliveryButton({
  deliveryId,
  status,
  csrfToken,
}: {
  deliveryId: string;
  status: string;
  csrfToken: string;
}) {
  const router = useRouter();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const openerRef = useRef<HTMLButtonElement>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  if (!["DELIVERED", "DEAD_LETTER"].includes(status)) return null;

  async function replay() {
    setBusy(true);
    setMessage(null);
    const result = await sendCommand(`/api/v1/webhook_deliveries/${deliveryId}/replay`, csrfToken);
    setMessage(
      result.ok
        ? "Replay scheduled with the original immutable event and endpoint version."
        : result.message,
    );
    setBusy(false);
    dialogRef.current?.close();
    openerRef.current?.focus();
    if (result.ok) router.refresh();
  }

  return (
    <div className="admin-action">
      <button
        ref={openerRef}
        className="button button-secondary"
        type="button"
        onClick={() => dialogRef.current?.showModal()}
      >
        Replay delivery
      </button>
      {message ? <p role="status">{message}</p> : null}
      <dialog
        ref={dialogRef}
        aria-labelledby={`replay-title-${deliveryId}`}
        onCancel={(event) => {
          if (busy) event.preventDefault();
        }}
      >
        <div className="dialog-content">
          <h3 id={`replay-title-${deliveryId}`}>Replay this delivery?</h3>
          <p>
            RelayPay will create a linked execution using the exact stored event bytes and captured
            endpoint version. The original attempt history remains unchanged.
          </p>
          <div className="dialog-actions">
            <button className="button button-secondary" type="button" disabled={busy} onClick={() => dialogRef.current?.close()}>
              Cancel
            </button>
            <button className="button button-primary" type="button" disabled={busy} onClick={replay}>
              {busy ? "Scheduling…" : "Confirm replay"}
            </button>
          </div>
        </div>
      </dialog>
    </div>
  );
}
