"use client";

import { useRouter } from "next/navigation";
import { ConfirmedAction } from "@/components/confirmed-action";
import { sendCommand } from "@/lib/console-command";
import { formatRupees } from "@/lib/format-money";

type Settlement = { settledAmount: number; items: unknown[] };

function outcomeMessage({ settledAmount, items }: Settlement): string {
  if (items.length === 0) return "Nothing was pending any more, so nothing moved.";
  return `Settled ${formatRupees(settledAmount)} from ${items.length} ${items.length === 1 ? "capture" : "captures"}.`;
}

export function SettleBalance({
  accountPath,
  csrfToken,
  pending,
  receivable,
}: {
  accountPath: string;
  csrfToken: string;
  pending: number;
  receivable: number;
}) {
  const router = useRouter();

  async function settle() {
    const result = await sendCommand<Settlement>(`${accountPath}/settlements`, csrfToken, {}, { repeatable: true });
    if (!result.ok) return { done: false, message: result.message };
    router.refresh();
    return { done: true, message: outcomeMessage(result.value) };
  }

  return (
    <ConfirmedAction
      label="Settle pending balance"
      title="Settle the pending balance?"
      confirmLabel="Confirm settlement"
      busyLabel="Settling…"
      offered={pending > 0}
      send={settle}
    >
      <p>
        This moves {formatRupees(pending)} out of pending, and anything captured since this page loaded.
        {receivable > 0
          ? ` It first repays the ${formatRupees(receivable)} the merchant owes; the rest becomes available.`
          : " It becomes available for payouts."}
      </p>
    </ConfirmedAction>
  );
}
