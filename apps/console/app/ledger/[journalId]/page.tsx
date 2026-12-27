import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { ConsoleShell } from "@/components/console-shell";
import { CheckMark, Money, Timestamp } from "@/components/evidence/shared";
import { SafeJson } from "@/components/evidence/safe-json";
import { SubjectLink, type Subject } from "@/components/subject-link";
import { consoleLoginPath, type QueryValue } from "@/lib/console-redirect";
import { readRecord, requireSession, selectEnvironment } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Journal postings" };

type Posting = {
  accountCode: string;
  accountName: string;
  side: "DEBIT" | "CREDIT";
  amount: number;
  currency: string;
};
type JournalDetail = {
  id: string;
  journalType: string;
  postedAt: string;
  debitTotal: number;
  creditTotal: number;
  balanced: boolean;
  postings: Posting[];
} & Subject;

export default async function JournalPostings({
  params,
  searchParams,
}: {
  params: Promise<{ journalId: string }>;
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const [{ journalId }, query] = await Promise.all([params, searchParams]);
  const path = `/ledger/${encodeURIComponent(journalId)}`;
  const session = await requireSession(path, query.environment);
  const login = consoleLoginPath(path, query.environment);
  const { environment } = await selectEnvironment(query.environment, login);
  if (!environment) notFound();
  const journal = await readRecord<JournalDetail>(
    `/api/admin/v1/environments/${encodeURIComponent(environment.id)}/journals/${encodeURIComponent(journalId)}`,
    login,
  );

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-evidence">
        <header className="evidence-page-header">
          <div>
            <Link className="back-link" href={`/ledger?environment=${encodeURIComponent(environment.id)}`}>
              ← Ledger journals
            </Link>
            <h1>{journal.journalType.charAt(0) + journal.journalType.slice(1).toLowerCase()} journal</h1>
          </div>
          <dl>
            <div>
              <dt>Journal</dt>
              <dd>{journal.id}</dd>
            </div>
            <div>
              <dt>For</dt>
              <dd><SubjectLink subject={journal} environmentId={environment.id} /></dd>
            </div>
            <div>
              <dt>Posted</dt>
              <dd><Timestamp value={journal.postedAt} /></dd>
            </div>
          </dl>
        </header>

        <section className="evidence-section" aria-labelledby="postings-title">
          <header className="evidence-section-heading">
            <h2 id="postings-title">Postings</h2>
            <p>Every posting for this journal, with its debit and credit totals.</p>
          </header>
          <div className={`invariant-banner ${journal.balanced ? "" : "invariant-query"}`} role="status">
            <CheckMark ok={journal.balanced} />
            <strong>{journal.balanced ? "Debits equal credits" : "Journal requires inspection"}</strong>
            <span>
              <Money paise={journal.debitTotal} /> debit · <Money paise={journal.creditTotal} /> credit
            </span>
          </div>
          <div className="table-scroll" tabIndex={0} aria-label="Scrollable journal postings table">
            <table>
              <caption>Postings for journal {journal.id}</caption>
              <thead>
                <tr>
                  <th scope="col">Account</th>
                  <th scope="col">Side</th>
                  <th scope="col" className="numeric">Amount</th>
                </tr>
              </thead>
              <tbody>
                {journal.postings.map((posting, index) => (
                  <tr key={`${posting.accountCode}-${posting.side}-${index}`}>
                    <td>
                      {posting.accountName}
                      <div>
                        <code>{posting.accountCode}</code>
                      </div>
                    </td>
                    <td>{posting.side}</td>
                    <td className="numeric">
                      <Money paise={posting.amount} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
        <SafeJson value={journal} />
      </main>
    </ConsoleShell>
  );
}
