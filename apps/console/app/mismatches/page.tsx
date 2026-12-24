import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Reconciliation mismatches" };

type Mismatch = { id: string; type: string; status: string; createdAt: string };

const statuses = ["OPEN", "ACKNOWLEDGED", "RESOLVED"] as const;
/** The API returns at most this many, newest first. */
const mismatchLimit = 500;

export default async function MismatchesPage({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue; status?: QueryValue }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/mismatches", query.environment);
  const login = consoleLoginPath("/mismatches", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  const status = statuses.find((item) => item === query.status);
  const mismatches = environment
    ? await readList<Mismatch[]>(
        `/api/admin/v1/environments/${environment.id}/reconciliation-mismatches${status ? `?status=${status}` : ""}`,
        login,
      )
    : [];

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Reconciliation mismatches</h1>
            <p>
              Differences between provider statements and RelayPay records. Acknowledging or resolving
              one records a decision; it never changes a payment or the ledger.
            </p>
          </div>
          <form className="environment-picker" method="get">
            <label htmlFor="environment">Environment</label>
            <select id="environment" name="environment" defaultValue={environment?.id}>
              {environments.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name} · {item.type.replaceAll("_", " ")}
                </option>
              ))}
            </select>
            <button className="button button-secondary" type="submit">Apply scope</button>
          </form>
        </header>
        <section className="resource-panel" aria-labelledby="mismatches-title">
          <div className="resource-heading">
            <div>
              <h2 id="mismatches-title">Mismatches</h2>
              <p className="resource-note">Newest first</p>
            </div>
            <form className="environment-picker" method="get" aria-label="Filter mismatches by status">
              {environment ? <input type="hidden" name="environment" value={environment.id} /> : null}
              <label htmlFor="status">Status</label>
              <select id="status" name="status" defaultValue={status ?? ""}>
                <option value="">All statuses</option>
                {statuses.map((item) => <option key={item} value={item}>{item}</option>)}
              </select>
              <button className="button button-secondary" type="submit">Apply filter</button>
            </form>
            {mismatches ? (
              <span className="record-count">
                {mismatches.length >= mismatchLimit ? "latest " : ""}{mismatches.length} mismatches
              </span>
            ) : null}
          </div>
          {mismatches === null ? (
            <div className="callout callout-danger" role="alert">Mismatches are temporarily unavailable.</div>
          ) : mismatches.length === 0 ? (
            <div className="resource-empty" role="status">
              <h3>No mismatches</h3>
              <p>No reconciliation mismatches match this scope and status filter.</p>
            </div>
          ) : (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable mismatches table">
              <table className="operations-table">
                <caption>Reconciliation mismatches, newest first</caption>
                <thead>
                  <tr>
                    <th scope="col">Mismatch</th>
                    <th scope="col">Type</th>
                    <th scope="col">Status</th>
                    <th scope="col">Found</th>
                  </tr>
                </thead>
                <tbody>
                  {mismatches.map((item) => (
                    <tr key={item.id}>
                      <td><Link href={withEnvironment(`/mismatches/${item.id}`, environment?.id)}>{item.id}</Link></td>
                      <td>{item.type.replaceAll("_", " ")}</td>
                      <td><StateBadge state={item.status} /></td>
                      <td><Timestamp value={item.createdAt} /></td>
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
