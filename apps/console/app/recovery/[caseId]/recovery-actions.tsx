"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { sendCommand } from "@/lib/console-command";
import { needsRole } from "@/lib/permissions";

type Action = {
  id: string;
  type: "PAYMENT_RETRY" | "MESSAGE";
  status: string;
  scheduledFor: string;
  due: boolean;
};

/** An accepted command is not a settled one: say what the action's own status says. */
function outcomeMessage(status: string | undefined): string {
  if (status === undefined) return "Saved. Recovery evidence and remaining actions were updated atomically.";
  if (status === "EXECUTED") return "Executed. The provider result is recorded under Scheduled actions.";
  if (status === "CANCELLED") return "Not executed. The action was cancelled.";
  return "The provider outcome is not known yet. Recover it by lookup; the action will not be sent again.";
}

const terminalStates = new Set(["RECOVERED", "TERMINATED"]);

export function RecoveryActions({
  environmentId,
  caseId,
  csrfToken,
  permitted,
  status,
  actions,
}: {
  environmentId: string;
  caseId: string;
  csrfToken: string;
  permitted: boolean;
  status: string;
  actions: Action[];
}) {
  const router = useRouter();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  async function command(path: string, body?: unknown) {
    setBusy(true);
    setMessage("");
    const result = await sendCommand<{ status?: string }>(
      `/api/admin/v1/environments/${environmentId}${path}`,
      csrfToken,
      body,
    );
    setBusy(false);
    setMessage(result.ok ? outcomeMessage(result.value.status) : result.message);
    if (result.ok) router.refresh();
  }

  const dueAction = actions.find(
    (item) =>
      ["SCHEDULED", "AMBIGUOUS"].includes(item.status) && item.due,
  );
  const terminal = terminalStates.has(status);
  return (
    <section className="resource-panel" aria-labelledby="recovery-actions-title">
      <div className="resource-heading">
        <div>
          <h2 id="recovery-actions-title">Next action</h2>
          <p className="resource-note">Policy and consent controlled</p>
        </div>
      </div>
      <div className="dispute-actions">
        {dueAction ? (
          <button
            className="button button-primary"
            disabled={busy || !permitted}
            onClick={() => command(`/recovery-actions/${dueAction.id}/execute`)}
          >
            {dueAction.status === "AMBIGUOUS"
              ? "Recover by provider lookup"
              : `Execute ${dueAction.type.replaceAll("_", " ").toLowerCase()}`}
          </button>
        ) : (
          <p className="supporting-copy">
            {terminal ? "The case is terminal. Every remaining action is suppressed." : "No action is due yet."}
          </p>
        )}
        {!terminal ? (
          <button
            className="button button-secondary"
            disabled={busy || !permitted}
            onClick={() =>
              command(`/recovery-cases/${caseId}/opt-outs`, {
                sourceEventId: `bev_${crypto.randomUUID().replaceAll("-", "")}`,
                channel: "ALL",
              })
            }
          >
            Record workflow-wide opt-out
          </button>
        ) : null}
        {!permitted && (dueAction || !terminal) ? (
          <p className="supporting-copy">Acting on this case {needsRole.operate}</p>
        ) : null}
      </div>
      {message ? (
        <p role="status" aria-live="polite">
          {message}
        </p>
      ) : null}
    </section>
  );
}
