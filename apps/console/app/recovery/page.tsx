import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { listLimit, RecordCount, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, type QueryValue } from "@/lib/console-redirect";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Subscription recovery" };

type RecoveryCase = {
  id: string;
  status: string;
  classification: string;
  paymentRetryCount: number;
  messageCount: number;
  expiresAt: string;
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
              Inspect bounded retries, synthetic messages, ambiguous outcomes, and terminal stops.
            </p>
          </div>
          <form className="environment-picker" method="get">
            <label htmlFor="environment">Environment</label>
            <select id="environment" name="environment" defaultValue={environment?.id}>
              {environments.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name} · {item.type}
                </option>
              ))}
            </select>
            <button className="button button-secondary" type="submit">
              Apply scope
            </button>
          </form>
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
              <p>Verified synthetic recurring-payment failures will appear here.</p>
            </div>
          ) : (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable recovery cases">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Case</th>
                    <th scope="col">Classification</th>
                    <th scope="col">State</th>
                    <th scope="col">Effects</th>
                    <th scope="col">Expires</th>
                  </tr>
                </thead>
                <tbody>
                  {cases.map((item) => (
                    <tr key={item.id}>
                      <td>
                        <Link href={`/recovery/${item.id}?environment=${environment?.id}`}>
                          {item.id}
                        </Link>
                      </td>
                      <td>{item.classification.replaceAll("_", " ")}</td>
                      <td>
                        <StateBadge state={item.status} />
                      </td>
                      <td>
                        {item.paymentRetryCount} retries · {item.messageCount} messages
                      </td>
                      <td><Timestamp value={item.expiresAt} /></td>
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
