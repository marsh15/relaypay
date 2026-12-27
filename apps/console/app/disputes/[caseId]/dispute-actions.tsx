"use client";

import { useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";
import type { DisputeStage } from "@/components/casework/disputes";
import { tooLong } from "@/components/casework/limits";
import { useCommand } from "@/components/casework/use-command";
import { ConfirmedAction } from "@/components/confirmed-action";
import { sendCommand } from "@/lib/console-command";
import type { Permissions } from "@/lib/permissions";

export type Draft = {
  id: string;
  version: number;
  authorType: string;
  classification: string;
  confidence: string;
  responseText: string;
  selectedEvidence: Array<{ recordType: string; recordId: string; fieldPaths: string[]; snapshotSha256: string }>;
  missingEvidence: string[];
};
type FrozenPackage = { id: string; version: number; approvalRequestId: string | null; makerIsCurrentUser: boolean };

/** What the network said to one submission. An accepted command is not yet an accepted package. */
function submissionMessage(status: string): string {
  if (status === "SUCCEEDED") return "Submitted.";
  if (status === "FAILED") return "The network did not take it.";
  return "The network has not answered yet.";
}

/** Saves the reply as the next draft. A saved draft never changes, so the text on screen is always one of them or unsaved. */
function ReplyEditor({
  casePath,
  csrfToken,
  draft,
  freezable,
  missing,
}: {
  casePath: string;
  csrfToken: string;
  draft: Draft;
  freezable: boolean;
  missing: ReactNode;
}) {
  const { busy, say, send, answer } = useCommand(csrfToken);
  const [shownDraft, setShownDraft] = useState(draft.id);
  const [text, setText] = useState(draft.responseText);
  if (shownDraft !== draft.id) {
    setShownDraft(draft.id);
    setText(draft.responseText);
  }
  const changed = text !== draft.responseText;

  function save() {
    const problem = text.trim() ? tooLong(text, 20_000) : "Write the reply first.";
    if (problem) say(problem);
    else if (freezable && !changed) say(`Nothing has changed since draft ${draft.version}.`);
    else {
      void send<{ version: number }>(
        `${casePath}/drafts`,
        {
          classification: draft.classification,
          confidence: draft.confidence,
          missingEvidence: draft.missingEvidence,
          responseText: text,
          citations: draft.selectedEvidence,
        },
        ({ version }) => `Saved as draft ${version}.`,
      );
    }
  }

  function freeze() {
    if (changed) say(`Save your changes as draft ${draft.version + 1} first. Only a saved draft can be frozen.`);
    else void send(`${casePath}/packages`, {});
  }

  function rewrite() {
    if (changed) say("Save your changes first. They stay in the case even when a newer draft replaces them.");
    else {
      void send<{ version: number }>(
        `${casePath}/agent-drafts`,
        {},
        ({ version }) => `Draft ${version} is the reply RelayPay writes from the evidence.`,
      );
    }
  }

  return (
    <div className="case-step">
      <label htmlFor="reply-text">Reply text</label>
      <textarea id="reply-text" rows={7} value={text} onChange={(event) => setText(event.target.value)} />
      {missing}
      <div className="case-buttons">
        <button className="button button-secondary" type="button" disabled={busy} onClick={save}>
          Save as draft {draft.version + 1}
        </button>
        {freezable ? (
          <button className="button button-primary" type="button" disabled={busy} onClick={freeze}>
            Freeze for approval
          </button>
        ) : null}
        {freezable && draft.authorType !== "AGENT" ? (
          <button className="button button-tertiary" type="button" disabled={busy} onClick={rewrite}>
            Write it again from the evidence
          </button>
        ) : null}
      </div>
      {answer}
    </div>
  );
}

function FirstDraft({ casePath, csrfToken }: { casePath: string; csrfToken: string }) {
  const { busy, send, answer } = useCommand(csrfToken);
  return (
    <div className="case-step">
      <button className="button button-primary" type="button" disabled={busy} onClick={() => void send(`${casePath}/agent-drafts`, {})}>
        {busy ? "Drafting…" : "Draft the reply"}
      </button>
      {answer}
    </div>
  );
}

function OutcomeCheck({ submitPath, csrfToken }: { submitPath: string; csrfToken: string }) {
  const { busy, send, answer } = useCommand(csrfToken);
  return (
    <div className="case-step">
      <button
        className="button button-primary"
        type="button"
        disabled={busy}
        onClick={() => void send<{ status: string }>(submitPath, {}, ({ status }) => submissionMessage(status))}
      >
        {busy ? "Asking…" : "Ask the network"}
      </button>
      {answer}
    </div>
  );
}

function Decision({
  environmentPath,
  csrfToken,
  item,
  missing,
}: {
  environmentPath: string;
  csrfToken: string;
  item: FrozenPackage;
  missing: ReactNode;
}) {
  const { busy, say, send, answer } = useCommand(csrfToken);
  const [note, setNote] = useState("");

  function decide(decision: "APPROVED" | "REJECTED") {
    const problem = tooLong(note, 1_000);
    if (problem) say(problem);
    else {
      void send(`${environmentPath}/approval-requests/${item.approvalRequestId}/decisions`, {
        decision,
        note: note.trim() || null,
      });
    }
  }

  return (
    <div className="case-step">
      <label htmlFor="decision-note">Note on your decision (optional)</label>
      <textarea
        id="decision-note"
        rows={2}
        value={note}
        aria-describedby="decision-note-hint"
        onChange={(event) => setNote(event.target.value)}
      />
      <p className="resource-note" id="decision-note-hint">
        It stays with the package. If you reject it, say what has to change.
      </p>
      {missing}
      <div className="case-buttons">
        <button className="button button-primary" type="button" disabled={busy} onClick={() => decide("APPROVED")}>
          Approve package {item.version}
        </button>
        <button className="button button-secondary" type="button" disabled={busy} onClick={() => decide("REJECTED")}>
          Reject package {item.version}
        </button>
      </div>
      {answer}
    </div>
  );
}

/**
 * What this person can do with the case now, around the reply and the package they are about (`children`).
 * What they cannot do is said once, in the sentence above.
 */
export function DisputeActions({
  environmentPath,
  caseId,
  csrfToken,
  permissions: { operate, decide },
  stage,
  draft,
  frozen,
  missing,
  children,
}: {
  environmentPath: string;
  caseId: string;
  csrfToken: string;
  permissions: Permissions;
  stage: DisputeStage;
  draft: Draft | null;
  frozen: FrozenPackage | null;
  missing: ReactNode;
  children: ReactNode;
}) {
  const router = useRouter();
  const casePath = `${environmentPath}/disputes/${caseId}`;
  const submitPath = `${environmentPath}/dispute-packages/${frozen?.id}/submit`;
  const editing = stage === "drafted" || stage === "rejected" || stage === "refused";
  const editor = operate && draft ? { casePath, csrfToken, draft, missing } : null;

  async function submit() {
    const result = await sendCommand<{ status: string }>(submitPath, csrfToken);
    if (result.ok) router.refresh();
    return { done: result.ok, message: result.ok ? submissionMessage(result.value.status) : result.message };
  }

  return (
    <>
      {operate && stage === "undrafted" ? <FirstDraft casePath={casePath} csrfToken={csrfToken} /> : null}
      {operate && stage === "unconfirmed" ? <OutcomeCheck submitPath={submitPath} csrfToken={csrfToken} /> : null}
      {editor && editing ? <ReplyEditor {...editor} freezable={stage === "drafted"} /> : null}
      <ConfirmedAction
        key={frozen?.id}
        label="Submit to the network"
        title={`Submit package ${frozen?.version} to the network?`}
        confirmLabel="Submit now"
        busyLabel="Submitting…"
        offered={operate && stage === "approved"}
        send={submit}
      >
        <p>The network gets this reply once. After that, neither the reply nor the package can be changed.</p>
        {missing}
      </ConfirmedAction>
      {children}
      {decide && stage === "undecided" && frozen && !frozen.makerIsCurrentUser ? (
        <Decision environmentPath={environmentPath} csrfToken={csrfToken} item={frozen} missing={missing} />
      ) : null}
      {editor && (stage === "undecided" || stage === "approved") ? (
        <details className="case-more">
          <summary>Change the reply</summary>
          <p className="supporting-copy">
            {stage === "approved"
              ? `Saving a new draft withdraws the approval of package ${frozen?.version}. The new reply has to be frozen and approved again.`
              : `Saving a new draft withdraws package ${frozen?.version}. The new reply has to be frozen again.`}
          </p>
          <ReplyEditor {...editor} missing={null} freezable={false} />
        </details>
      ) : null}
    </>
  );
}
