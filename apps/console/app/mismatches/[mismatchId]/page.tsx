import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { SafeJson } from "@/components/evidence/safe-json";
import { Money, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { permissionsFor } from "@/lib/permissions";
import { readRecord, requireEnvironmentId, requireSession } from "@/lib/server-reads";
import { MismatchActions } from "./mismatch-actions";

export const metadata: Metadata = { title: "Reconciliation mismatch" };

type Side = { amount: number; currency: string; status: string; feeAmount?: number; taxAmount?: number; gstAmount?: number };
type EvidenceVersion = {
  version: number;
  sha256: string;
  createdAt: string;
  evidence: {
    reason: string;
    statementItem: (Side & { id: string; kind: string }) | null;
    providerOperation: { id: string; kind: string; status: string } | null;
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
  evidenceVersions: EvidenceVersion[];
};

function SideRow({ label, reference, side }: { label: string; reference?: string; side: Side | null }) {
  const tax = side?.taxAmount ?? side?.gstAmount;
  return (
    <tr>
      <th scope="row">{label}</th>
      {side ? (
        <>
          <td><code>{reference}</code></td>
          <td><StateBadge state={side.status} /></td>
          <td className="numeric">
            {side.currency === "INR" ? <Money paise={side.amount} /> : `${side.amount} ${side.currency}`}
          </td>
          <td className="numeric">{side.feeAmount === undefined ? "Not stated" : <Money paise={side.feeAmount} />}</td>
          <td className="numeric">{tax === undefined ? "Not stated" : <Money paise={tax} />}</td>
        </>
      ) : (
        <td colSpan={5}>No record</td>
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
  const environmentId = requireEnvironmentId(query.environment);
  const item = await readRecord<Mismatch>(
    `/api/admin/v1/environments/${environmentId}/reconciliation-mismatches/${encodeURIComponent(mismatchId)}`,
    consoleLoginPath(path, environmentId),
  );
  const latest = item.evidenceVersions[0];

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <Link className="back-link" href={withEnvironment("/mismatches", environmentId)}>← Mismatches</Link>
            <h1>{item.id}</h1>
            <p>{item.type.replaceAll("_", " ")} · found <Timestamp value={item.createdAt} /></p>
          </div>
          <StateBadge state={item.status} />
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
              <p className="supporting-copy">{latest.evidence.reason}</p>
              <div className="table-scroll" tabIndex={0} aria-label="Scrollable mismatch evidence">
                <table className="operations-table">
                  <thead>
                    <tr>
                      <th scope="col">Source</th>
                      <th scope="col">Reference</th>
                      <th scope="col">Status</th>
                      <th scope="col" className="numeric">Amount</th>
                      <th scope="col" className="numeric">Fee</th>
                      <th scope="col" className="numeric">Tax</th>
                    </tr>
                  </thead>
                  <tbody>
                    <SideRow label="Provider statement" reference={latest.evidence.statementItem?.id} side={latest.evidence.statementItem} />
                    <SideRow label="RelayPay record" reference={latest.evidence.internal?.resourceId} side={latest.evidence.internal} />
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
            {item.compensatingJournalId ? <div><dt>Compensating journal</dt><dd>{item.compensatingJournalId}</dd></div> : null}
          </dl>
          <MismatchActions
            path={`/api/admin/v1/environments/${environmentId}/reconciliation-mismatches/${item.id}`}
            csrfToken={session.csrfToken}
            status={item.status}
            permitted={permissionsFor(session.organisationRole).administer}
          />
        </section>
      </main>
    </ConsoleShell>
  );
}
