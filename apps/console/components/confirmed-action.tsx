"use client";

import { useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { ConfirmDialog } from "@/components/confirm-dialog";

/** `done` means there is nothing left to do here, so the button goes and its message stays. */
export type ActionOutcome = { done: boolean; message: string };

/** A button that asks first, sends one command and says how it ended. */
export function ConfirmedAction({
  label,
  title,
  children,
  confirmLabel,
  busyLabel,
  offered,
  send,
}: {
  label: string;
  title: string;
  children: ReactNode;
  confirmLabel: string;
  busyLabel: string;
  offered: boolean;
  send: () => Promise<ActionOutcome>;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const openerRef = useRef<HTMLButtonElement>(null);
  const messageRef = useRef<HTMLParagraphElement>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [message, setMessage] = useState("");
  const available = offered && !done;
  if (!available && !message) return null;

  async function confirm() {
    setBusy(true);
    setMessage("");
    const outcome = await send();
    dialogRef.current?.close();
    flushSync(() => {
      setBusy(false);
      setDone(outcome.done);
      setMessage(outcome.message);
    });
    (openerRef.current ?? messageRef.current)?.focus();
  }

  return (
    <div className="admin-action">
      {available ? (
        <button ref={openerRef} className="button button-secondary" type="button" onClick={() => dialogRef.current?.showModal()}>
          {label}
        </button>
      ) : null}
      <p ref={messageRef} role="status" tabIndex={-1}>{message}</p>
      <ConfirmDialog
        dialogRef={dialogRef}
        title={title}
        confirmLabel={confirmLabel}
        busyLabel={busyLabel}
        busy={busy}
        onConfirm={() => void confirm()}
      >
        {children}
      </ConfirmDialog>
    </div>
  );
}
