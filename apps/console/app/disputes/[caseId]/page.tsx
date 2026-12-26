import type { Metadata } from "next";
import Link from "next/link";
import { disputeReasons, disputeStage, reasonLabel, type DisputeStage } from "@/components/casework/disputes";
import { NextStep } from "@/components/casework/next-step";
import { AnswerBy, Coded, joined, Line } from "@/components/casework/words";
import { ConsoleShell } from "@/components/console-shell";
import { SafeJson } from "@/components/evidence/safe-json";
import { Digest, Money, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { fieldLabel } from "@/lib/field-label";
import { needsRole, permissionsFor, type Permissions } from "@/lib/permissions";
import { locateEnvironment, readRecord, requireSession } from "@/lib/server-reads";
import { DisputeActions, type Draft } from "./dispute-actions";

export const metadata: Metadata = { title: "Dispute case" };

type Decision = { result: string; by: string | null; note: string | null; at: string };
type Submission = { status: string; responseCode: string | null; sentAt: string; completedAt: string | null };
type Package = {
  id: string;
  version: number;
  draftId: string | null;
  status: string;
  sha256: string;
  byteLength: number;
  frozenAt: string;
  approvalRequestId: string | null;
  approvalStatus: string | null;
  makerIsCurrentUser: boolean;
  preparedBy: string | null;
  decision: Decision | null;
  submission: Submission | null;
};
type DisputeCase = {
  id: string;
  networkDisputeId: string;
  reasonCode: string;
  amount: number;
  status: string;
  dueAt: string;
  payment: { id: string; merchantReference: string; amount: number; customer: string };
  evidence: Record<string, unknown>;
  drafts: Draft[];
  packages: Package[];
};

/** What the case waits for, and what this person can do about it. */
function nextStep(stage: DisputeStage, { operate, decide }: Permissions, frozen: Package | null): string {
  const name = `package ${frozen?.version}`;
  switch (stage) {
    case "undrafted":
      return operate
        ? "There is no draft yet. RelayPay writes the first one from the evidence, and you can change every word of it."
        : `There is no draft yet. Writing one ${needsRole.operate}`;
    case "drafted":
      return operate
        ? "Read the draft and change what is wrong. Then freeze it, so that someone else can approve exactly this reply."
        : `The reply is still a draft. Working on it ${needsRole.operate}`;
    case "undecided":
      if (frozen?.makerIsCurrentUser) return `You prepared ${name}, so someone else has to approve or reject it.`;
      return decide
        ? `The network will get exactly this reply. Read it, then approve or reject ${name}.`
        : `This reply waits for a decision on ${name}, which ${needsRole.decide}`;
    case "rejected": {
      const decision = frozen?.decision;
      const reason = decision?.note ? ` ${decision.by ?? "The approver"} wrote: “${decision.note}”` : "";
      return operate
        ? `The reply in ${name} was rejected. Change it and save it as a new draft, then freeze it again.${reason}`
        : `The reply in ${name} was rejected. Changing it ${needsRole.operate}`;
    }
    case "approved":
      return operate
        ? `The reply in ${name} is approved. The network does not have it until you submit it.`
        : `The reply in ${name} is approved, but the network does not have it yet. Submitting it ${needsRole.operate}`;
    case "unconfirmed":
      return `The network has not confirmed ${name}, and it may have it. ${
        operate ? "Asking again never sends it twice." : `Asking again ${needsRole.operate}`
      }`;
    case "refused":
      return `The network did not take ${name}, and RelayPay does not send it again. ${
        operate ? "Save a new draft, then freeze it for a new decision." : `Preparing a new one ${needsRole.operate}`
      }`;
    case "answered":
      return `The network has the reply in ${name}. Nothing here can be changed any more.`;
  }
}

function Evidence({ item, draft }: { item: DisputeCase; draft: Draft | null }) {
  const asked = disputeReasons[item.reasonCode]?.evidence ?? [];
  const supplied = Object.keys(item.evidence).filter((field) => field !== "paymentId");
  const cited = new Set(draft?.selectedEvidence.flatMap((citation) => citation.fieldPaths));
  return [...new Set([...asked, ...supplied])].map((field) => {
    const value = item.evidence[field];
    const leftOut = draft !== null && !cited.has(field) && !cited.has("$");
    return (
      <div key={field}>
        <dt>{fieldLabel(field)}</dt>
        <dd>
          {value === undefined ? (
            <span className="case-missing">Missing</span>
          ) : (
            <>
              {typeof value === "string" ? value : JSON.stringify(value)}
              {leftOut ? <div className="resource-note">Not used in draft {draft.version}</div> : null}
            </>
          )}
        </dd>
      </div>
    );
  });
}

function DecisionText({ decision }: { decision: Decision }) {
  return (
    <>
      {decision.by ?? "An unknown person"}, <Timestamp value={decision.at} />
      <div>{decision.note ? <q>{decision.note}</q> : "Without a note"}</div>
    </>
  );
}

function NetworkAnswer({ submission }: { submission: Submission }) {
  const { status, responseCode, completedAt } = submission;
  const answer = status === "SUCCEEDED" ? "Accepted" : status === "FAILED" ? "Not accepted" : "No final answer yet";
  return (
    <>
      {responseCode ? <Coded code={responseCode}>{answer}</Coded> : answer}
      {completedAt ? <>, <Timestamp value={completedAt} /></> : null}
    </>
  );
}

/** Who prepared a package, who decided on it, and what became of it. */
function PackageRecord({ item, download }: { item: Package; download: string }) {
  const { decision, submission } = item;
  return (
    <dl className="case-lines">
      <Line label="Prepared by">{item.preparedBy ?? "An unknown person"}, <Timestamp value={item.frozenAt} /></Line>
      {decision ? (
        <Line label={decision.result === "APPROVED" ? "Approved by" : "Rejected by"}><DecisionText decision={decision} /></Line>
      ) : null}
      {submission ? <Line label="Sent"><Timestamp value={submission.sentAt} /></Line> : null}
      {submission ? <Line label="Network answer"><NetworkAnswer submission={submission} /></Line> : null}
      <Line label="File">
        <a href={download}>Download the ZIP</a>, {item.byteLength.toLocaleString("en-IN")} bytes. It holds the reply, the
        evidence it uses and the provider&apos;s signed payment record.
      </Line>
      <Line label="SHA-256"><Digest value={item.sha256} /></Line>
    </dl>
  );
}

export default async function DisputeCasePage({
  params,
  searchParams,
}: {
  params: Promise<{ caseId: string }>;
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const [{ caseId }, query] = await Promise.all([params, searchParams]);
  const path = `/disputes/${encodeURIComponent(caseId)}`;
  const session = await requireSession(path, query.environment);
  const record = (id: string) => `/api/admin/v1/environments/${id}/disputes/${encodeURIComponent(caseId)}`;
  const environmentId = await locateEnvironment(query.environment, path, record);
  const environmentPath = `/api/admin/v1/environments/${environmentId}`;
  const item = await readRecord<DisputeCase>(record(environmentId), consoleLoginPath(path, environmentId));
  const permissions = permissionsFor(session.organisationRole);
  // A new draft invalidates the packages before it, but not one that was sent: that one holds the reply.
  const frozen = item.packages.find((entry) => entry.status !== "INVALIDATED") ?? null;
  const draft = item.drafts.find((entry) => entry.id === frozen?.draftId) ?? item.drafts[0] ?? null;
  const earlier = item.packages.filter((entry) => entry !== frozen);
  const stage = disputeStage(item.status, draft !== null, frozen);
  const editing = permissions.operate && ["drafted", "rejected", "refused"].includes(stage);
  const lacking = (draft?.missingEvidence ?? []).map((field) => fieldLabel(field).toLowerCase());
  const missing = lacking.length ? (
    <p className="case-warning">
      This reply goes out without the {joined(lacking)}. The network may decide against the merchant for that.
    </p>
  ) : null;
  const download = (entry: Package) => `/backend${environmentPath}/dispute-packages/${entry.id}/download`;

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <Link className="back-link" href={withEnvironment("/disputes", environmentId)}>← Disputes</Link>
            <h1>{item.networkDisputeId}</h1>
            <p>{disputeReasons[item.reasonCode]?.claim} <StateBadge state={item.status} /></p>
          </div>
          <dl className="review-facts">
            <div><dt>Case</dt><dd>{item.id}</dd></div>
          </dl>
        </header>

        <div className="case-leaves">
          <section className="resource-panel" aria-labelledby="claim-title">
            <div className="resource-heading"><div><h2 id="claim-title">What is disputed</h2></div></div>
            <dl className="fact-grid case-facts">
              <div>
                <dt>Reason</dt>
                <dd><Coded code={item.reasonCode}>{reasonLabel(item.reasonCode)}</Coded></dd>
              </div>
              <div>
                <dt>Disputed amount</dt>
                <dd><Money paise={item.amount} /> of <Money paise={item.payment.amount} /> ordered</dd>
              </div>
              <div>
                <dt>Answer by</dt>
                <dd><AnswerBy dueAt={item.dueAt} status={item.status} /></dd>
              </div>
              <div>
                <dt>Payment</dt>
                <dd>
                  <Link href={withEnvironment(`/payments/${item.payment.id}`, environmentId)}>
                    {item.payment.merchantReference}
                  </Link>
                  <div><code>{item.payment.id}</code></div>
                </dd>
              </div>
              <div>
                <dt>Customer</dt>
                <dd>{item.payment.customer}</dd>
              </div>
            </dl>
            <h3 className="case-subheading">Evidence</h3>
            <dl className="fact-grid case-facts"><Evidence item={item} draft={draft} /></dl>
            {lacking.length && stage !== "answered" ? (
              <p className="supporting-copy">Evidence is fixed once a dispute is recorded. The reply can still explain what is missing.</p>
            ) : null}
          </section>

          <section className="resource-panel" aria-labelledby="reply-title">
            <div className="resource-heading">
              <div>
                <h2 id="reply-title">Reply to the network</h2>
                {draft ? (
                  <p className="resource-note">
                    Draft {draft.version},{" "}
                    {draft.authorType === "AGENT" ? "written by RelayPay from the evidence" : "changed by a person"}
                  </p>
                ) : null}
              </div>
            </div>
            <NextStep stage={stage}>{nextStep(stage, permissions, frozen)}</NextStep>
            <DisputeActions
              environmentPath={environmentPath}
              caseId={item.id}
              csrfToken={session.csrfToken}
              permissions={permissions}
              stage={stage}
              draft={draft}
              frozen={frozen}
              missing={missing}
            >
              {draft && !editing ? <blockquote className="case-reply">{draft.responseText}</blockquote> : null}
              {frozen ? (
                <>
                  <h3 className="case-subheading">
                    Package {frozen.version} <StateBadge state={frozen.approvalStatus ?? frozen.status} />
                  </h3>
                  <PackageRecord item={frozen} download={download(frozen)} />
                </>
              ) : null}
            </DisputeActions>
          </section>
        </div>

        {earlier.length ? (
          <section className="resource-panel" aria-labelledby="earlier-title">
            <div className="resource-heading">
              <div>
                <h2 id="earlier-title">Earlier packages</h2>
                <p className="resource-note">Replaced by a newer draft or package. None of them can be approved or sent any more</p>
              </div>
            </div>
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable earlier packages">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Package</th>
                    <th scope="col">Prepared by</th>
                    <th scope="col">Decision</th>
                    <th scope="col">Network answer</th>
                    <th scope="col">File</th>
                  </tr>
                </thead>
                <tbody>
                  {earlier.map((entry) => (
                    <tr key={entry.id}>
                      <th scope="row">{entry.version}</th>
                      <td>
                        {entry.preparedBy ?? "An unknown person"}
                        <div><Timestamp value={entry.frozenAt} /></div>
                      </td>
                      <td>
                        {entry.decision ? (
                          <>
                            <StateBadge state={entry.decision.result} />
                            <div><DecisionText decision={entry.decision} /></div>
                          </>
                        ) : (
                          "None"
                        )}
                      </td>
                      <td>{entry.submission ? <NetworkAnswer submission={entry.submission} /> : "Not sent"}</td>
                      <td><a href={download(entry)}>Package {entry.version} ZIP</a></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        ) : null}

        <SafeJson value={item} label="The whole case as JSON" />
      </main>
    </ConsoleShell>
  );
}
