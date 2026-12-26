import type { Metadata } from "next";
import Link from "next/link";
import { reasonLabel } from "@/components/casework/disputes";
import { AnswerBy } from "@/components/casework/words";
import { ConsoleShell } from "@/components/console-shell";
import { EnvironmentPicker } from "@/components/environment-picker";
import { listLimit, Money, RecordCount, StateBadge } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { needsRole, permissionsFor } from "@/lib/permissions";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";
import { RecordDispute } from "./record-dispute";

export const metadata: Metadata = { title: "Dispute response" };

type Dispute = {
  id: string;
  networkDisputeId: string;
  reasonCode: string;
  amount: number;
  status: string;
  dueAt: string;
};

export default async function DisputesPage({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue; payment?: QueryValue }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/disputes", query.environment);
  const login = consoleLoginPath("/disputes", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  const disputes = environment
    ? await readList<Dispute[]>(`/api/admin/v1/environments/${environment.id}/disputes?limit=${listLimit}`, login)
    : [];
  // Another page links here with the payment whose dispute is to be recorded.
  const payment = typeof query.payment === "string" ? query.payment : "";

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Dispute response</h1>
            <p>
              A customer disputes a payment with the card network, and the merchant has until a set time to answer.
              One person drafts the reply, another approves it, and it is submitted once.
            </p>
          </div>
          <EnvironmentPicker environments={environments} selected={environment} />
        </header>
        {!environment ? null : permissionsFor(session.organisationRole).operate ? (
          <details className="case-more" open={payment !== ""}>
            <summary>Record a dispute</summary>
            <RecordDispute
              key={payment}
              environmentId={environment.id}
              csrfToken={session.csrfToken}
              payment={payment}
            />
          </details>
        ) : (
          <p className="supporting-copy">Recording a dispute {needsRole.operate}</p>
        )}
        <section className="resource-panel" aria-labelledby="dispute-queue-title">
          <div className="resource-heading">
            <div>
              <h2 id="dispute-queue-title">Cases</h2>
              <p className="resource-note">Newest first</p>
            </div>
            {disputes ? <RecordCount count={disputes.length} noun="cases" /> : null}
          </div>
          {disputes === null ? (
            <div className="callout callout-danger" role="alert">Dispute cases are temporarily unavailable.</div>
          ) : disputes.length === 0 ? (
            <div className="resource-empty" role="status">
              <h3>No dispute cases</h3>
              <p>
                The card network does not report disputes here by itself. When it tells you about one, an analyst or
                administrator records it on this page.
              </p>
            </div>
          ) : (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable dispute cases">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Dispute</th>
                    <th scope="col">Reason</th>
                    <th scope="col" className="numeric">Amount</th>
                    <th scope="col">State</th>
                    <th scope="col">Answer by</th>
                  </tr>
                </thead>
                <tbody>
                  {disputes.map((item) => (
                    <tr key={item.id}>
                      <th scope="row">
                        <Link href={withEnvironment(`/disputes/${item.id}`, environment?.id)}>{item.networkDisputeId}</Link>
                        <div><code>{item.id}</code></div>
                      </th>
                      <td>{reasonLabel(item.reasonCode)}</td>
                      <td className="numeric"><Money paise={item.amount} /></td>
                      <td><StateBadge state={item.status} /></td>
                      <td><AnswerBy dueAt={item.dueAt} status={item.status} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </main>
    </ConsoleShell>
  );
}
