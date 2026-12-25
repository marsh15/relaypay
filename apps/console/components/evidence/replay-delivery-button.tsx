"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { ConfirmDialog } from "@/components/confirm-dialog";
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
  const [message, setMessage] = useState("");
  if (!["DELIVERED", "DEAD_LETTER"].includes(status)) return null;

  async function replay() {
    setBusy(true);
    setMessage("");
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
      <p role="status">{message}</p>
      <ConfirmDialog
        dialogRef={dialogRef}
        title="Replay this delivery?"
        confirmLabel="Confirm replay"
        busyLabel="Scheduling…"
        busy={busy}
        onConfirm={() => void replay()}
      >
        <p>
          RelayPay will create a linked execution using the exact stored event bytes and captured
          endpoint version. The original attempt history remains unchanged.
        </p>
      </ConfirmDialog>
    </div>
  );
}
