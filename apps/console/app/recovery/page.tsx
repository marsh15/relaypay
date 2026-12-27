import type { Metadata } from "next";
import Link from "next/link";
import { classificationWords } from "@/components/casework/recovery";
import { counted } from "@/components/casework/words";
import { ConsoleShell } from "@/components/console-shell";
import { EnvironmentPicker } from "@/components/environment-picker";
import { listLimit, Money, RecordCount, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Subscription recovery" };

type RecoveryCase = {
  id: string;
  status: string;
  classification: string;
  paymentRetryCount: number;
  messageCount: number;
  expiresAt: string;
  customer: { merchantCustomerReference: string; displayName: string | null };
  planReference: string;
  amount: number;
};

export default async function RecoveryPage({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/recovery", query.environment);
  const login = consoleLoginPath("/recovery", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  const cases = environment
    ? await readList<RecoveryCase[]>(
        `/api/admin/v1/environments/${environment.id}/recovery-cases?limit=${listLimit}`,
        login,
      )
    : [];

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Subscription recovery</h1>
            <p>
              After a declined subscription charge, RelayPay charges again and writes to the customer by itself: a
              few times, at set times, and only as the decline and the customer&apos;s consent allow. A person steps
              in to stop it.
            </p>
          </div>
          <EnvironmentPicker environments={environments} selected={environment} />
        </header>
        <section className="resource-panel" aria-labelledby="recovery-queue-title">
          <div className="resource-heading">
            <div>
              <h2 id="recovery-queue-title">Recovery cases</h2>
              <p className="resource-note">Newest first</p>
            </div>
            {cases ? <RecordCount count={cases.length} noun="cases" /> : null}
          </div>
          {cases === null ? (
            <div className="callout callout-danger" role="alert">Recovery cases are temporarily unavailable.</div>
          ) : cases.length === 0 ? (
            <div className="resource-empty" role="status">
              <h3>No recovery cases</h3>
              <p>A case opens when a subscription charge is reported as declined.</p>
            </div>
          ) : (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable recovery cases">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Customer</th>
                    <th scope="col">Plan</th>
                    <th scope="col" className="numeric">Amount</th>
                    <th scope="col">After the decline</th>
                    <th scope="col">Done so far</th>
                    <th scope="col">State</th>
                    <th scope="col">Ends by</th>
                  </tr>
                </thead>
                <tbody>
                  {cases.map((item) => (
                    <tr key={item.id}>
                      <th scope="row">
                        <Link href={withEnvironment(`/recovery/${item.id}`, environment?.id)}>
                          {item.customer.displayName ?? item.customer.merchantCustomerReference}
                        </Link>
                        <div><code>{item.id}</code></div>
                      </th>
                      <td>{item.planReference}</td>
                      <td className="numeric"><Money paise={item.amount} /></td>
                      <td>{classificationWords(item.classification)}</td>
                      <td>
                        {counted(item.messageCount, "message")}, {counted(item.paymentRetryCount, "charge")}
                      </td>
                      <td><StateBadge state={item.status} /></td>
                      <td>{item.status === "SCHEDULED" ? <Timestamp value={item.expiresAt} /> : "Ended"}</td>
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
