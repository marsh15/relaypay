"use client";

import { useRouter } from "next/navigation";
import { useRef, type ReactNode } from "react";
import { useCommand } from "@/components/casework/use-command";
import { ConfirmedAction } from "@/components/confirmed-action";
import { sendCommand } from "@/lib/console-command";
import { formatRupees } from "@/lib/format-money";

/** An accepted command is not a settled one, so this says what became of the action itself. */
function startedMessage(status: string): string {
  if (status === "EXECUTED") return "Done.";
  if (status === "CANCELLED") return "Not sent. It was cancelled.";
  return "Sent, without a final answer yet. RelayPay keeps asking and never sends it twice.";
}

/** Charges the customer now, after asking. RelayPay would make the same charge by itself. */
export function StartCharge({
  path,
  csrfToken,
  customer,
  amount,
}: {
  path: string;
  csrfToken: string;
  customer: string;
  amount: number;
}) {
  const router = useRouter();

  async function charge() {
    const result = await sendCommand<{ status: string }>(path, csrfToken);
    if (result.ok) router.refresh();
    return { done: result.ok, message: result.ok ? startedMessage(result.value.status) : result.message };
  }

  return (
    <ConfirmedAction
      label={`Charge ${formatRupees(amount)} now`}
      title={`Charge ${customer} ${formatRupees(amount)}?`}
      confirmLabel="Charge now"
      busyLabel="Charging…"
      offered
      send={charge}
    >
      <p>
        This charges the payment method of the subscription once, for this invoice. It is the charge that is due now,
        not an extra one.
      </p>
    </ConfirmedAction>
  );
}

/** Sends a due message now, or asks how something that was already sent ended. */
export function StartAction({ path, csrfToken, label }: { path: string; csrfToken: string; label: string }) {
  const { busy, send, answer } = useCommand(csrfToken);
  return (
    <div className="case-step">
      <button
        className="button button-secondary"
        type="button"
        disabled={busy}
        onClick={() => void send<{ status: string }>(path, {}, ({ status }) => startedMessage(status))}
      >
        {label}
      </button>
      {answer}
    </div>
  );
}

/** Records that the customer opted out, which ends this case only. `children` says what that cancels. */
export function StopRecovery({
  path,
  csrfToken,
  customer,
  offered,
  children,
}: {
  path: string;
  csrfToken: string;
  customer: string;
  offered: boolean;
  children: ReactNode;
}) {
  const router = useRouter();
  // Kept for the next try: with the same id, an opt-out whose answer was lost is not recorded twice.
  const eventId = useRef("");

  async function stop() {
    eventId.current ||= `bev_${crypto.randomUUID().replaceAll("-", "")}`;
    const result = await sendCommand(
      path,
      csrfToken,
      { sourceEventId: eventId.current, channel: "ALL" },
      { repeatable: true },
    );
    if (result.ok) router.refresh();
    return { done: result.ok, message: result.ok ? "Stopped." : result.message };
  }

  return (
    <ConfirmedAction
      label="Stop recovery of this invoice"
      title={`Stop contacting and charging ${customer} for this invoice?`}
      confirmLabel="Stop recovery"
      busyLabel="Stopping…"
      offered={offered}
      send={stop}
    >
      {children}
    </ConfirmedAction>
  );
}
