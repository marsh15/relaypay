"use client";

import { useId, type ReactNode, type RefObject } from "react";

/** Asks before a command is sent. The caller opens it with showModal() and closes it afterwards. */
export function ConfirmDialog({
  dialogRef,
  title,
  children,
  confirmLabel,
  busyLabel,
  busy,
  onConfirm,
}: {
  dialogRef: RefObject<HTMLDialogElement | null>;
  title: string;
  children: ReactNode;
  confirmLabel: string;
  busyLabel: string;
  busy: boolean;
  onConfirm: () => void;
}) {
  const titleId = useId();
  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      onCancel={(event) => {
        if (busy) event.preventDefault();
      }}
    >
      <div className="dialog-content">
        <h3 id={titleId}>{title}</h3>
        {children}
        <div className="dialog-actions">
          <button className="button button-secondary" type="button" disabled={busy} onClick={() => dialogRef.current?.close()}>
            Cancel
          </button>
          <button className="button button-primary" type="button" disabled={busy} onClick={onConfirm}>
            {busy ? busyLabel : confirmLabel}
          </button>
        </div>
      </div>
    </dialog>
  );
}
