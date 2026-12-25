"use client";

import { useRouter } from "next/navigation";
import { ConfirmedAction } from "@/components/confirmed-action";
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

  async function replay() {
    const result = await sendCommand(`/api/v1/webhook_deliveries/${deliveryId}/replay`, csrfToken);
    if (result.ok) router.refresh();
    return {
      done: false,
      message: result.ok
        ? "Replay scheduled with the original immutable event and endpoint version."
        : result.message,
    };
  }

  return (
    <ConfirmedAction
      label="Replay delivery"
      title="Replay this delivery?"
      confirmLabel="Confirm replay"
      busyLabel="Scheduling…"
      offered={["DELIVERED", "DEAD_LETTER"].includes(status)}
      send={replay}
    >
      <p>
        RelayPay will create a linked execution using the exact stored event bytes and captured
        endpoint version. The original attempt history remains unchanged.
      </p>
    </ConfirmedAction>
  );
}
