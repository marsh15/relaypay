import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { listLimit, RecordCount, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, type QueryValue } from "@/lib/console-redirect";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";
import { permissionsFor } from "@/lib/permissions";
import { RiskReviewLauncher } from "./launcher";

export const metadata: Metadata = { title: "Merchant risk review" };

type RiskReview = {
  id: string;
  siteRef: string;
  status: string;
  scoreVersion: number;
  createdAt: string;
};

export default async function RiskPage({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/risk", query.environment);
  const login = consoleLoginPath("/risk", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  const reviews = environment
    ? await readList<RiskReview[]>(
        `/api/admin/v1/environments/${environment.id}/risk-reviews?limit=${listLimit}`,
        login,
      )
    : [];

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Merchant risk review</h1>
            <p>
              Deterministic checks, model claim findings with exact citations, and hard-stop
              escalations on synthetic merchant sites.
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
        {environment ? (
          <RiskReviewLauncher
            environmentId={environment.id}
            csrfToken={session.csrfToken}
            permitted={permissionsFor(session.organisationRole).operate}
          />
        ) : null}
        <section className="resource-panel" aria-labelledby="risk-queue-title">
          <div className="resource-heading">
            <div>
              <h2 id="risk-queue-title">Reviews</h2>
              <p className="resource-note">Newest first</p>
            </div>
            {reviews ? <RecordCount count={reviews.length} noun="reviews" /> : null}
          </div>
          {reviews === null ? (
            <div className="callout callout-danger" role="alert">Risk reviews are temporarily unavailable.</div>
          ) : reviews.length === 0 ? (
            <div className="resource-empty" role="status">
              <h3>No reviews yet</h3>
              <p>Start a review for one of the synthetic merchant sites above.</p>
            </div>
          ) : (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable risk reviews">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Review</th>
                    <th scope="col">Site</th>
                    <th scope="col">State</th>
                    <th scope="col">Created</th>
                  </tr>
                </thead>
                <tbody>
                  {reviews.map((item) => (
                    <tr key={item.id}>
                      <td>
                        <Link href={`/risk/${item.id}?environment=${environment?.id}`}>
                          {item.id}
                        </Link>
                      </td>
                      <td>{item.siteRef.replaceAll("_", " ").toLowerCase()}</td>
                      <td>
                        <StateBadge state={item.status} />
                      </td>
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
