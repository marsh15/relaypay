"use client";

import { useRouter } from "next/navigation";
import { ConfirmedAction } from "@/components/confirmed-action";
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

  async function retry() {
    const result = await sendCommand<LookupAnswer>(
      `/api/v1/operations/${operationId}/retry_lookup`,
      csrfToken,
    );
    if (!result.ok) return { done: false, message: result.message };
    if (refresh) router.refresh();
    return { done: result.value.status !== "REQUIRES_REVIEW", message: outcomeMessage(result.value) };
  }

  return (
    <ConfirmedAction
      label="Retry status lookup"
      title="Query provider status?"
      confirmLabel="Confirm lookup"
      busyLabel="Querying…"
      offered={status === "REQUIRES_REVIEW"}
      send={retry}
    >
      <p>This action performs a status-only lookup using the stable key. It never repeats the provider mutation.</p>
    </ConfirmedAction>
  );
}
