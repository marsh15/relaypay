import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { EnvironmentPicker } from "@/components/environment-picker";
import { Money, Timestamp } from "@/components/evidence/shared";
import { SubjectLink, type Subject } from "@/components/subject-link";
import { consoleLoginPath, type QueryValue } from "@/lib/console-redirect";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Ledger journals" };

type Journal = {
  id: string;
  journalType: string;
  /** The total of its debits, which equals its credits. */
  amount: number;
  postedAt: string;
} & Subject;
type JournalsPage = { data: Journal[]; nextCursor: string | null };

export default async function LedgerWorkspace({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue; after?: string }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/ledger", query.environment);
  const login = consoleLoginPath("/ledger", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);

  let page: JournalsPage = { data: [], nextCursor: null };
  let error: string | null = null;
  if (environment) {
    const params = new URLSearchParams({ limit: "25" });
    if (query.after) params.set("after", query.after);
    const journals = await readList<JournalsPage>(
      `/api/admin/v1/environments/${encodeURIComponent(environment.id)}/operations/journals?${params}`,
      login,
    );
    if (journals) page = journals;
    else error = "Ledger journals are temporarily unavailable.";
  }

  const scope = `environment=${encodeURIComponent(environment?.id ?? "")}`;

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Ledger journals</h1>
            <p>Read-only journals. Open one to see every posting and its debit and credit totals.</p>
          </div>
          <EnvironmentPicker environments={environments} selected={environment} />
        </header>

        <section className="resource-panel" aria-labelledby="journals-title">
          <div className="resource-heading">
            <div>
              <h2 id="journals-title">Journals</h2>
            </div>
            <span className="record-count">
              {page.data.length} {page.data.length === 1 ? "journal" : "journals"} on this page
            </span>
          </div>
          {error ? <div className="callout callout-danger" role="alert">{error}</div> : null}
          {!environment ? (
            <div className="resource-empty" role="status">
              <h3>No active environments</h3>
              <p>Create an organisation environment before opening the ledger.</p>
            </div>
          ) : null}
          {environment && !error && page.data.length === 0 ? (
            <div className="resource-empty" role="status">
              <h3>No journals</h3>
              <p>This scoped synthetic environment has no posted journals yet.</p>
            </div>
          ) : null}
          {page.data.length > 0 ? (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable journals table">
              <table className="operations-table">
                <caption>Posted journals, newest first</caption>
                <thead>
                  <tr>
                    <th scope="col">Journal</th>
                    <th scope="col" className="numeric">Amount</th>
                    <th scope="col">For</th>
                    <th scope="col">Posted</th>
                  </tr>
                </thead>
                <tbody>
                  {page.data.map((journal) => (
                    <tr key={journal.id}>
                      <td>
                        <Link href={`/ledger/${encodeURIComponent(journal.id)}?${scope}`}>
                          {journal.journalType.replaceAll("_", " ")}
                        </Link>
                        <div><code>{journal.id}</code></div>
                      </td>
                      <td className="numeric"><Money paise={journal.amount} /></td>
                      <td><SubjectLink subject={journal} environmentId={environment?.id ?? ""} /></td>
                      <td><Timestamp value={journal.postedAt} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
          <div className="pagination-actions">
            {query.after ? (
              <Link className="button button-secondary" href={`/ledger?${scope}`}>
                First page
              </Link>
            ) : (
              <span />
            )}
            {page.nextCursor ? (
              <Link
                className="button button-primary"
                href={`/ledger?${scope}&after=${encodeURIComponent(page.nextCursor)}`}
              >
                Next page
              </Link>
            ) : null}
          </div>
        </section>
      </main>
    </ConsoleShell>
  );
}
