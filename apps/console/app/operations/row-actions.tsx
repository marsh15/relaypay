"use client";

import { useRouter } from "next/navigation";
import { ConfirmedAction } from "@/components/confirmed-action";
import { sendCommand } from "@/lib/console-command";
import { formatRupees } from "@/lib/format-money";

export function RetryPayout({
  path,
  csrfToken,
  amount,
  beneficiary,
  status,
  failureCode,
}: {
  path: string;
  csrfToken: string;
  amount: number;
  beneficiary: string;
  status: string;
  failureCode: string | null;
}) {
  const router = useRouter();
  const neverArrived = failureCode === "BANK_EFFECT_NOT_FOUND";

  async function retry() {
    const result = await sendCommand(path, csrfToken, {}, { repeatable: true });
    if (result.ok) router.refresh();
    return {
      done: result.ok,
      message: result.ok ? "A new attempt is on its way to the bank." : result.message,
    };
  }

  return (
    <ConfirmedAction
      label="Retry payout"
      title="Pay this again?"
      confirmLabel="Confirm retry"
      busyLabel="Reserving…"
      offered={status === "FAILED"}
      send={retry}
    >
      <p>
        {neverArrived ? "The last attempt never reached the bank" : "The bank refused the last attempt"}, so nothing
        was paid. This reserves {formatRupees(amount)} again and sends it to {beneficiary}.
        {neverArrived ? null : " If the reason for the refusal still holds, it fails again."}
      </p>
    </ConfirmedAction>
  );
}

export function RevokeKey({
  path,
  csrfToken,
  name,
  status,
}: {
  path: string;
  csrfToken: string;
  name: string;
  status: string;
}) {
  const router = useRouter();

  async function revoke() {
    const result = await sendCommand(path, csrfToken);
    if (result.ok) router.refresh();
    return { done: result.ok, message: result.ok ? "Revoked. The key is refused from now on." : result.message };
  }

  return (
    <ConfirmedAction
      label="Revoke key"
      title={`Revoke ${name}?`}
      confirmLabel="Revoke now"
      busyLabel="Revoking…"
      offered={status === "ACTIVE"}
      send={revoke}
    >
      <p>
        Every version of this key is refused at once, and whatever still uses it stops working. It cannot be undone.
        To replace a key without an interruption, create the new one first.
      </p>
    </ConfirmedAction>
  );
}
