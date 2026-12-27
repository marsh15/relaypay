import type { Metadata } from "next";
import Link from "next/link";
import { siteName } from "@/components/casework/risk";
import { ConsoleShell } from "@/components/console-shell";
import { EnvironmentPicker } from "@/components/environment-picker";
import { listLimit, RecordCount, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { needsRole, permissionsFor } from "@/lib/permissions";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";
import { RiskReviewLauncher } from "./launcher";

export const metadata: Metadata = { title: "Merchant risk review" };

type RiskReview = { id: string; siteRef: string; status: string; createdAt: string };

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
              RelayPay checks a stored copy of a merchant&apos;s site and scores what it finds. Something serious, such
              as counterfeit goods, waits for a person to decide.
            </p>
          </div>
          <EnvironmentPicker environments={environments} selected={environment} />
        </header>
        {environment ? (
          <section className="resource-panel" aria-labelledby="risk-launcher-title">
            <div className="resource-heading">
              <div>
                <h2 id="risk-launcher-title">Start a review</h2>
                <p className="resource-note">Each site is reviewed once. Running it again opens the review it already has</p>
              </div>
            </div>
            {permissionsFor(session.organisationRole).operate ? (
              <RiskReviewLauncher environmentId={environment.id} csrfToken={session.csrfToken} />
            ) : (
              <p className="supporting-copy">Running a review {needsRole.operate}</p>
            )}
          </section>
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
              <p>Start one for one of the stored merchant sites above.</p>
            </div>
          ) : (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable risk reviews">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Merchant site</th>
                    <th scope="col">Site reference</th>
                    <th scope="col">State</th>
                    <th scope="col">Reviewed</th>
                  </tr>
                </thead>
                <tbody>
                  {reviews.map((item) => (
                    <tr key={item.id}>
                      <th scope="row">
                        <Link href={withEnvironment(`/risk/${item.id}`, environment?.id)}>{siteName(item.siteRef)}</Link>
                        <div><code>{item.id}</code></div>
                      </th>
                      <td><code>{item.siteRef}</code></td>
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
