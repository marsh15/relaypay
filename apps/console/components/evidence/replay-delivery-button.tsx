"use client";

import { useRouter } from "next/navigation";
import { ConfirmedAction } from "@/components/confirmed-action";
import { sendCommand } from "@/lib/console-command";

export function ReplayDeliveryButton({
  deliveryId,
  eventType,
  status,
  csrfToken,
}: {
  deliveryId: string;
  eventType: string | null;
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
      label={`Replay ${eventType ?? "delivery"}`}
      title="Replay this delivery?"
      confirmLabel="Confirm replay"
      busyLabel="Scheduling…"
      offered={["DELIVERED", "DEAD_LETTER"].includes(status)}
      send={replay}
    >
      <p>
        RelayPay sends {eventType ?? "the event"} again, with the exact stored bytes, to the endpoint version it was
        first sent to. The earlier attempts stay as they are.
      </p>
    </ConfirmedAction>
  );
}
