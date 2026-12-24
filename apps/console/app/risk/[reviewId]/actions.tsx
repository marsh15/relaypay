"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { sendCommand } from "@/lib/console-command";
import { needsRole, type Permissions } from "@/lib/permissions";

const DISPOSITIONS = ["REJECT_ONBOARDING", "REQUEST_DOCUMENTS", "CLOSE_NO_ACTION"] as const;

export function RiskActions({
  environmentId,
  reviewId,
  csrfToken,
  permissions,
  escalationStatus,
}: {
  environmentId: string;
  reviewId: string;
  csrfToken: string;
  permissions: Permissions;
  escalationStatus: string | null;
}) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [note, setNote] = useState("");
  const [disposition, setDisposition] = useState<(typeof DISPOSITIONS)[number]>(
    "REQUEST_DOCUMENTS",
  );

  async function command(path: string, body: unknown) {
    setBusy(true);
    setMessage("");
    const result = await sendCommand(
      `/api/admin/v1/environments/${environmentId}/risk-reviews/${reviewId}${path}`,
      csrfToken,
      body,
    );
    setBusy(false);
    setMessage(
      result.ok
        ? "Recorded. Immutable evidence, findings, and scores are unchanged."
        : result.message,
    );
    if (!result.ok) return;
    setNote("");
    router.refresh();
  }

  const open = escalationStatus === "OPEN";
  return (
    <section className="resource-panel" aria-labelledby="risk-actions-title">
      <div className="resource-heading">
        <div>
          <h2 id="risk-actions-title">Reviewer actions</h2>
          <p className="resource-note">Annotate and disposition only</p>
        </div>
      </div>
      <div className="settlement-ask">
        <label htmlFor="risk-note">Annotation</label>
        <textarea
          id="risk-note"
          rows={2}
          maxLength={2000}
          value={note}
          onChange={(event) => setNote(event.target.value)}
        />
        <button
          type="button"
          className="button button-secondary"
          disabled={busy || !permissions.operate || note.trim().length === 0}
          onClick={() => void command("/annotations", { note })}
        >
          Add annotation
        </button>
        {permissions.operate ? null : (
          <p className="supporting-copy">Adding an annotation {needsRole.operate}</p>
        )}
        {open ? (
          <>
            <label htmlFor="risk-disposition">Disposition</label>
            <select
              id="risk-disposition"
              value={disposition}
              onChange={(event) =>
                setDisposition(event.target.value as (typeof DISPOSITIONS)[number])
              }
            >
              {DISPOSITIONS.map((item) => (
                <option key={item} value={item}>
                  {item.replaceAll("_", " ").toLowerCase()}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="button button-primary"
              disabled={busy || !permissions.decide || note.trim().length === 0}
              onClick={() => void command("/escalation/disposition", { disposition, note })}
            >
              Record disposition
            </button>
            {permissions.decide ? null : (
              <p className="supporting-copy">Recording a disposition {needsRole.decide}</p>
            )}
          </>
        ) : (
          <p className="supporting-copy">
            {escalationStatus === "DISPOSITIONED"
              ? "This escalation is dispositioned."
              : "This review is not escalated."}
          </p>
        )}
        {message ? (
          <p role="status" aria-live="polite">
            {message}
          </p>
        ) : null}
      </div>
    </section>
  );
}
