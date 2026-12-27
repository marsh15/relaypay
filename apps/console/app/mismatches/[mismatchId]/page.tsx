import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { SafeJson } from "@/components/evidence/safe-json";
import { Money, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { formatGap } from "@/lib/format-time";
import { mismatchMeaning } from "@/lib/mismatch-types";
import { permissionsFor } from "@/lib/permissions";
import { locateEnvironment, readRecord, requireSession } from "@/lib/server-reads";
import { MismatchActions } from "./mismatch-actions";

export const metadata: Metadata = { title: "Reconciliation mismatch" };

type Side = { amount: number; currency: string; status: string; feeAmount?: number; taxAmount?: number; gstAmount?: number };
type EvidenceVersion = {
  version: number;
  sha256: string;
  createdAt: string;
  evidence: {
    reason: string;
    /** Evidence recorded before the times were added has neither. */
    statementItem: (Side & { id: string; kind: string; occurredAt?: string }) | null;
    providerOperation: { id: string; kind: string; status: string; createdAt?: string } | null;
    internal: (Side & { resourceId: string }) | null;
  };
};
type Mismatch = {
  id: string;
  type: string;
  status: string;
  createdAt: string;
  acknowledgementNote: string | null;
  resolutionNote: string | null;
  resolvedAt: string | null;
  compensatingJournalId: string | null;
  runId: string;
  sourceReference: string;
  paymentIntentId: string | null;
  merchantReference: string | null;
  evidenceVersions: EvidenceVersion[];
};

function Reason({ type, evidence }: { type: string; evidence: EvidenceVersion["evidence"] }) {
  const reason = <p>{evidence.reason.charAt(0).toUpperCase() + evidence.reason.slice(1)}.</p>;
  if (type !== "TIMING") return reason;
  const provider = evidence.statementItem?.occurredAt;
  const recorded = evidence.providerOperation?.createdAt;
  if (!provider || !recorded) {
    return (
      <>
        {reason}
        <p className="callout callout-waiting">
          This evidence was recorded without both times. Record the current evidence to see them.
        </p>
      </>
    );
  }
  const order = Date.parse(provider) < Date.parse(recorded) ? "before" : "after";
  return (
    <p>
      The provider dates it <strong>{formatGap(provider, recorded)} {order}</strong> RelayPay recorded it.
      Up to a day apart counts as matched.
    </p>
  );
}

function SideRow({
  label,
  reference,
  kind,
  time,
  side,
}: {
  label: string;
  reference?: string;
  kind?: string;
  time?: string;
  side: Side | null;
}) {
  const tax = side?.taxAmount ?? side?.gstAmount;
  return (
    <tr>
      <th scope="row">{label}</th>
      {side ? (
        <>
          <td>
            <code>{reference}</code>
            {kind ? <div>{kind}</div> : null}
          </td>
          <td><StateBadge state={side.status} /></td>
          <td>{time ? <Timestamp value={time} /> : "Not recorded"}</td>
          <td className="numeric">
            {side.currency === "INR" ? <Money paise={side.amount} /> : `${side.amount} ${side.currency}`}
          </td>
          <td className="numeric">{side.feeAmount === undefined ? "Not stated" : <Money paise={side.feeAmount} />}</td>
          <td className="numeric">{tax === undefined ? "Not stated" : <Money paise={tax} />}</td>
        </>
      ) : (
        <td colSpan={6}>No record</td>
      )}
    </tr>
  );
}

export default async function MismatchPage({
  params,
  searchParams,
}: {
  params: Promise<{ mismatchId: string }>;
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const [{ mismatchId }, query] = await Promise.all([params, searchParams]);
  const path = `/mismatches/${encodeURIComponent(mismatchId)}`;
  const session = await requireSession(path, query.environment);
  const record = (id: string) =>
    `/api/admin/v1/environments/${id}/reconciliation-mismatches/${encodeURIComponent(mismatchId)}`;
  const environmentId = await locateEnvironment(query.environment, path, record);
  const item = await readRecord<Mismatch>(record(environmentId), consoleLoginPath(path, environmentId));
  const latest = item.evidenceVersions[0];

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <Link className="back-link" href={withEnvironment("/mismatches", environmentId)}>← Mismatches</Link>
            <h1>{item.type.replaceAll("_", " ").toLowerCase().replace(/^./, (first) => first.toUpperCase())}</h1>
            <p>{mismatchMeaning(item.type)} <StateBadge state={item.status} /></p>
          </div>
          <dl className="review-facts">
            <div>
              <dt>Payment</dt>
              <dd>
                {item.paymentIntentId ? (
                  <Link href={withEnvironment(`/payments/${item.paymentIntentId}`, environmentId)}>
                    {item.merchantReference}
                  </Link>
                ) : (
                  "Not known to RelayPay"
                )}
              </dd>
            </div>
            <div>
              <dt>Statement</dt>
              <dd>
                <Link href={`/mismatches?${new URLSearchParams({ environment: environmentId, run: item.runId })}`}>
                  {item.sourceReference}
                </Link>
              </dd>
            </div>
            <div><dt>Found</dt><dd><Timestamp value={item.createdAt} /></dd></div>
            <div><dt>Mismatch</dt><dd>{item.id}</dd></div>
          </dl>
        </header>
        <section className="resource-panel mismatch-section" aria-labelledby="mismatch-evidence-title">
          <div className="resource-heading">
            <div>
              <h2 id="mismatch-evidence-title">Evidence</h2>
              <p className="resource-note">
                {latest ? <>Version {latest.version}, recorded <Timestamp value={latest.createdAt} /></> : "No evidence recorded"}
              </p>
            </div>
          </div>
          {latest ? (
            <>
              <Reason type={item.type} evidence={latest.evidence} />
              <div className="table-scroll" tabIndex={0} aria-label="Scrollable mismatch evidence">
                <table className="operations-table">
                  <thead>
                    <tr>
                      <th scope="col">Source</th>
                      <th scope="col">Reference</th>
                      <th scope="col">Status</th>
                      <th scope="col">Time</th>
                      <th scope="col" className="numeric">Amount</th>
                      <th scope="col" className="numeric">Fee</th>
                      <th scope="col" className="numeric">Tax</th>
                    </tr>
                  </thead>
                  <tbody>
                    <SideRow
                      label="Provider statement"
                      reference={latest.evidence.statementItem?.id}
                      kind={latest.evidence.statementItem?.kind}
                      time={latest.evidence.statementItem?.occurredAt}
                      side={latest.evidence.statementItem}
                    />
                    <SideRow
                      label="RelayPay record"
                      reference={latest.evidence.internal?.resourceId}
                      kind={latest.evidence.providerOperation?.kind}
                      time={latest.evidence.providerOperation?.createdAt}
                      side={latest.evidence.internal}
                    />
                  </tbody>
                </table>
              </div>
              <SafeJson value={item.evidenceVersions} />
            </>
          ) : null}
        </section>
        <section className="resource-panel mismatch-section" aria-labelledby="mismatch-decision-title">
          <div className="resource-heading">
            <div>
              <h2 id="mismatch-decision-title">Decision</h2>
              <p className="resource-note">Operator annotations, not financial facts</p>
            </div>
          </div>
          <dl className="correlation-strip">
            <div><dt>Acknowledgement</dt><dd>{item.acknowledgementNote ?? "Not acknowledged"}</dd></div>
            <div><dt>Resolution</dt><dd>{item.resolutionNote ?? "Not resolved"}</dd></div>
            {item.resolvedAt ? <div><dt>Resolved</dt><dd><Timestamp value={item.resolvedAt} /></dd></div> : null}
            {item.compensatingJournalId ? <div><dt>Compensating journal</dt><dd><Link href={withEnvironment(`/ledger/${item.compensatingJournalId}`, environmentId)}>{item.compensatingJournalId}</Link></dd></div> : null}
          </dl>
          <MismatchActions
            path={`/api/admin/v1/environments/${environmentId}/reconciliation-mismatches/${item.id}`}
            csrfToken={session.csrfToken}
            status={item.status}
            permitted={permissionsFor(session.organisationRole).operate}
          />
        </section>
      </main>
    </ConsoleShell>
  );
}
