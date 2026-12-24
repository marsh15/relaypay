"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { sendCommand } from "@/lib/console-command";
import { needsRole, type Permissions } from "@/lib/permissions";

type Draft = { classification: string; confidence: string; responseText: string; selectedEvidence: Array<{recordType:string;recordId:string;fieldPaths:string[];snapshotSha256:string}>; missingEvidence: string[] };
type Package = { id: string; status: string; approvalRequestId: string | null; approvalStatus: string | null; makerIsCurrentUser?: boolean };

/** Only a submission returns a status, and an accepted one may still be unknown or refused. */
function outcomeMessage(status: string | undefined): string {
  if (status === undefined) return "Saved. The immutable case history has been updated.";
  if (status === "SUCCEEDED") return "Submitted. The network accepted the approved package.";
  if (status === "FAILED") return "Not submitted. Edit the draft to submit again.";
  return "The network outcome is not known yet. Check it again; the package will not be sent twice.";
}

export function DisputeActions({
  environmentId,
  caseId,
  caseStatus,
  csrfToken,
  permissions,
  latestDraft,
  latestPackage,
}: {
  environmentId: string;
  caseId: string;
  caseStatus: string;
  csrfToken: string;
  permissions: Permissions;
  latestDraft: Draft | null;
  latestPackage: Package | null;
}) {
  const router = useRouter();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");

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

  function decide(decision: "APPROVED" | "REJECTED", requestId: string) {
    void command(`/approval-requests/${requestId}/decisions`, { decision, note: note.trim() || null });
  }

  function saveRevision(event: FormEvent<HTMLFormElement>, draft: Draft) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    void command(`/disputes/${caseId}/drafts`, {
      classification: draft.classification,
      confidence: draft.confidence,
      missingEvidence: draft.missingEvidence,
      responseText: String(data.get("responseText")),
      citations: draft.selectedEvidence,
    });
  }

  // The API refuses drafts and packages from here on (DISPUTE_ALREADY_SUBMITTED).
  const closed = caseStatus === "SUBMITTING" || caseStatus === "SUBMITTED";
  const operate = busy || !permissions.operate;
  const awaitingApproval = latestPackage?.approvalStatus === "PENDING" && latestPackage.approvalRequestId;

  return (
    <section className="resource-panel" aria-labelledby="case-actions-title">
      <div className="resource-heading">
        <div>
          <h2 id="case-actions-title">Review and submit</h2>
        </div>
      </div>
      <div className="dispute-actions">
        {closed ? (
          <p className="supporting-copy">
            {caseStatus === "SUBMITTED"
              ? "The package was submitted. Drafts and packages are closed."
              : "A submission is in progress. Drafts and packages are closed."}
          </p>
        ) : (
          <button className="button button-secondary" disabled={operate} onClick={() => command(`/disputes/${caseId}/agent-drafts`)}>
            Generate evidence draft
          </button>
        )}
        {latestDraft && !closed ? (
          <>
            <form onSubmit={(event) => saveRevision(event, latestDraft)}>
              <label htmlFor="responseText">Analyst response</label>
              <textarea id="responseText" name="responseText" rows={8} defaultValue={latestDraft.responseText} required maxLength={20000} />
              <p className="supporting-copy">Saving creates a new version and invalidates every prior approval.</p>
              <button className="button button-secondary" disabled={operate} type="submit">
                Save immutable revision
              </button>
            </form>
            <button className="button button-primary" disabled={operate} onClick={() => command(`/disputes/${caseId}/packages`)}>
              Freeze exact package
            </button>
          </>
        ) : null}
        {awaitingApproval && latestPackage?.makerIsCurrentUser ? (
          <p className="supporting-copy">A second approver must decide</p>
        ) : awaitingApproval ? (
          <>
            <label htmlFor="decisionNote">Decision note</label>
            <textarea id="decisionNote" rows={2} maxLength={1000} value={note} onChange={(event) => setNote(event.target.value)} />
            <button className="button button-secondary" disabled={busy || !permissions.decide} onClick={() => decide("APPROVED", awaitingApproval)}>
              Approve exact package
            </button>
            <button className="button button-secondary" disabled={busy || !permissions.decide} onClick={() => decide("REJECTED", awaitingApproval)}>
              Reject package
            </button>
          </>
        ) : null}
        {latestPackage?.status === "APPROVED" && caseStatus === "REQUIRES_REVIEW" ? (
          // The API keeps a failed attempt final, so submitting the same package again does nothing.
          <p className="supporting-copy">
            This package was not submitted. Save a revision and freeze a new package to submit again.
          </p>
        ) : latestPackage?.status === "APPROVED" ? (
          <button className="button button-primary" disabled={operate} onClick={() => command(`/dispute-packages/${latestPackage.id}/submit`)}>
            {caseStatus === "SUBMITTING" ? "Check submission outcome" : "Submit approved bytes"}
          </button>
        ) : null}
        {latestPackage ? (
          <a className="button button-secondary" href={`/backend/api/admin/v1/environments/${environmentId}/dispute-packages/${latestPackage.id}/download`}>
            Download frozen ZIP
          </a>
        ) : null}
        {!permissions.operate && caseStatus !== "SUBMITTED" ? (
          <p className="supporting-copy">Working on this case {needsRole.operate}</p>
        ) : null}
        {!permissions.decide && awaitingApproval && !latestPackage?.makerIsCurrentUser ? (
          <p className="supporting-copy">Approving the package {needsRole.decide}</p>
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
